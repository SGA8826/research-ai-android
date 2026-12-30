import os, re, json, uuid, sqlite3, hashlib
from pathlib import Path
from typing import Optional
from contextlib import contextmanager
import httpx
from fastapi import FastAPI, HTTPException, UploadFile, File, Form
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
from dotenv import load_dotenv

load_dotenv()
BASE = Path(__file__).resolve().parent
DB = BASE / "research_ai.db"
UPLOADS = BASE / "uploads"
UPLOADS.mkdir(exist_ok=True)

app = FastAPI(title="Research AI", version="0.2.0")

def conn():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c

def init_db():
    with conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS papers(
          id TEXT PRIMARY KEY, title TEXT NOT NULL, year INTEGER, authors TEXT,
          venue TEXT, doi TEXT, url TEXT, abstract TEXT, source TEXT,
          created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS notes(
          id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT, content TEXT NOT NULL,
          tags TEXT DEFAULT '', created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS pdfs(
          id TEXT PRIMARY KEY, filename TEXT, stored_name TEXT, title TEXT,
          extracted_text TEXT, pages INTEGER, created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS reading_log(
          id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT, action TEXT,
          created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        """)
init_db()

def reconstruct_abstract(inv):
    if not inv: return ""
    words = [(p, w) for w, positions in inv.items() for p in positions]
    return " ".join(w for _, w in sorted(words))[:15000]

def normalize_openalex(x):
    authors = [((a.get("author") or {}).get("display_name")) for a in x.get("authorships", [])[:10]]
    return {"id": x.get("id") or "", "title": x.get("title") or "Untitled",
      "year": x.get("publication_year"), "authors": [a for a in authors if a],
      "venue": ((x.get("primary_location") or {}).get("source") or {}).get("display_name"),
      "doi": x.get("doi"), "url": x.get("doi") or x.get("id"),
      "abstract": reconstruct_abstract(x.get("abstract_inverted_index")), "source": "OpenAlex"}

def normalize_crossref(x):
    title = (x.get("title") or ["Untitled"])[0]
    authors = [(" ".join(filter(None,[a.get("given"),a.get("family")]))) for a in x.get("author",[])[:10]]
    date = x.get("published-print") or x.get("published-online") or x.get("created") or {}
    parts = date.get("date-parts", [[None]])[0]
    return {"id": "https://api.crossref.org/works/"+x.get("DOI",""),
      "title": title, "year": parts[0] if parts else None, "authors": authors,
      "venue": (x.get("container-title") or [None])[0], "doi": x.get("DOI"),
      "url": x.get("URL"), "abstract": re.sub("<[^>]+>","",x.get("abstract",""))[:12000],
      "source":"Crossref"}

def normalize_arxiv(entry):
    ns = {"a":"http://www.w3.org/2005/Atom"}
    def get(tag):
        el=entry.find("a:"+tag,ns)
        return el.text.strip() if el is not None and el.text else ""
    authors=[e.text for e in entry.findall("a:author/a:name",ns)]
    published=get("published")
    return {"id":get("id"),"title":re.sub(r"\s+"," ",get("title")),
      "year":int(published[:4]) if published[:4].isdigit() else None,
      "authors":authors[:10],"venue":"arXiv preprint","doi":None,
      "url":get("id"),"abstract":get("summary"),"source":"arXiv"}

@app.get("/")
async def home(): return FileResponse(BASE/"static/index.html")

@app.get("/api/search")
async def search(q: str, source: str="all", year_from: Optional[int]=None, limit: int=10):
    if not q.strip(): raise HTTPException(400,"请输入检索关键词")
    limit=max(1,min(limit,20)); results=[]; errors=[]
    async with httpx.AsyncClient(timeout=25,headers={"User-Agent":"ResearchAI/0.2 (academic research assistant)"}) as client:
        tasks=[]
        if source in ("all","openalex"):
            p={"search":q,"per-page":limit,"sort":"relevance_score:desc"}
            if year_from: p["filter"]=f"from_publication_date:{year_from}-01-01"
            if os.getenv("OPENALEX_MAILTO"): p["mailto"]=os.getenv("OPENALEX_MAILTO")
            tasks.append(("OpenAlex",client.get("https://api.openalex.org/works",params=p)))
        if source in ("all","crossref"):
            p={"query":q,"rows":limit}
            if year_from: p["filter"]=f"from-pub-date:{year_from}-01-01"
            tasks.append(("Crossref",client.get("https://api.crossref.org/works",params=p)))
        if source in ("all","arxiv"):
            tasks.append(("arXiv",client.get("https://export.arxiv.org/api/query",params={"search_query":"all:"+q,"start":0,"max_results":limit})))
        if source in ("all","semantic"):
            key=os.getenv("SEMANTIC_SCHOLAR_API_KEY")
            headers={"x-api-key":key} if key else {}
            tasks.append(("Semantic Scholar",client.get("https://api.semanticscholar.org/graph/v1/paper/search",
              params={"query":q,"limit":limit,"fields":"title,year,authors,venue,abstract,externalIds,url"},headers=headers)))
        import asyncio
        async def run_one(name, request):
            try:
                r=await request; r.raise_for_status()
                if name=="OpenAlex": return [normalize_openalex(x) for x in r.json().get("results",[])]
                if name=="Crossref": return [normalize_crossref(x) for x in r.json().get("message",{}).get("items",[])]
                if name=="arXiv":
                    import xml.etree.ElementTree as ET
                    root=ET.fromstring(r.text)
                    return [normalize_arxiv(e) for e in root.findall("{http://www.w3.org/2005/Atom}entry")]
                data=r.json()
                return [{"id":x.get("paperId"),"title":x.get("title") or "Untitled","year":x.get("year"),
                  "authors":[a.get("name") for a in x.get("authors",[])[:10]],"venue":x.get("venue"),
                  "doi":(x.get("externalIds") or {}).get("DOI"),"url":x.get("url"),
                  "abstract":x.get("abstract") or "","source":"Semantic Scholar"} for x in data.get("data",[])]
            except Exception as e:
                errors.append(f"{name}: {str(e)[:130]}"); return []
        batches=await asyncio.gather(*[run_one(n,t) for n,t in tasks])
        for batch in batches: results.extend(batch)
    seen=set(); unique=[]
    for p in results:
        key=(p.get("doi") or p.get("id") or p.get("title","")).lower()
        if key and key not in seen: seen.add(key); unique.append(p)
    return {"count":len(unique),"results":unique,"errors":errors}

class SavePaper(BaseModel):
    paper: dict
@app.post("/api/library")
async def save_paper(req: SavePaper):
    p=req.paper
    if not p.get("title"): raise HTTPException(400,"论文标题不能为空")
    pid=p.get("doi") or p.get("id") or str(uuid.uuid4())
    with conn() as c:
        c.execute("""INSERT OR REPLACE INTO papers(id,title,year,authors,venue,doi,url,abstract,source)
        VALUES(?,?,?,?,?,?,?,?,?)""",(pid,p["title"],p.get("year"),json.dumps(p.get("authors",[]),ensure_ascii=False),
        p.get("venue"),p.get("doi"),p.get("url"),p.get("abstract"),p.get("source")))
    return {"saved":True,"id":pid}

@app.get("/api/library")
async def library():
    with conn() as c:
        rows=c.execute("SELECT * FROM papers ORDER BY created_at DESC").fetchall()
        out=[]
        for r in rows:
            p=dict(r); p["authors"]=json.loads(p["authors"] or "[]")
            p["notes"]=[dict(n) for n in c.execute("SELECT * FROM notes WHERE paper_id=? ORDER BY created_at DESC",(p["id"],))]
            out.append(p)
    return {"results":out}

class NoteIn(BaseModel):
    paper_id:str
    content:str
    tags:str=""
@app.post("/api/notes")
async def add_note(n:NoteIn):
    with conn() as c:
        cur=c.execute("INSERT INTO notes(paper_id,content,tags) VALUES(?,?,?)",(n.paper_id,n.content,n.tags))
        return {"id":cur.lastrowid,"saved":True}
@app.delete("/api/library/{paper_id}")
async def delete_paper(paper_id:str):
    with conn() as c:
        c.execute("DELETE FROM papers WHERE id=?",(paper_id,))
        c.execute("DELETE FROM notes WHERE paper_id=?",(paper_id,))
    return {"deleted":True}

@app.post("/api/pdf")
async def upload_pdf(file: UploadFile=File(...)):
    if not file.filename.lower().endswith(".pdf"): raise HTTPException(400,"目前仅支持 PDF 文件")
    data=await file.read()
    if len(data)>30*1024*1024: raise HTTPException(413,"PDF 文件不能超过 30 MB")
    try:
        import fitz
        doc=fitz.open(stream=data,filetype="pdf")
        pages=len(doc)
        text="\n\n".join(f"[第 {i+1} 页]\n"+page.get_text("text") for i,page in enumerate(doc))
        title=doc.metadata.get("title") or Path(file.filename).stem
        doc.close()
    except Exception as e: raise HTTPException(422,f"PDF 解析失败或文件受保护：{str(e)[:160]}")
    if not text.strip(): raise HTTPException(422,"未提取到可搜索文本。该 PDF 可能是扫描件，需要 OCR 版本。")
    pid=str(uuid.uuid4()); stored=pid+".pdf"
    (UPLOADS/stored).write_bytes(data)
    with conn() as c:
        c.execute("INSERT INTO pdfs(id,filename,stored_name,title,extracted_text,pages) VALUES(?,?,?,?,?,?)",
          (pid,file.filename,stored,title,text,pages))
    return {"id":pid,"filename":file.filename,"title":title,"pages":pages,"characters":len(text),
            "preview":text[:1600],"message":"PDF 文本提取完成"}

@app.get("/api/pdf")
async def list_pdfs():
    with conn() as c:
        rows=c.execute("SELECT id,filename,title,pages,created_at,length(extracted_text) as characters FROM pdfs ORDER BY created_at DESC").fetchall()
    return {"results":[dict(x) for x in rows]}

@app.get("/api/pdf/{pdf_id}")
async def get_pdf(pdf_id:str):
    with conn() as c: row=c.execute("SELECT id,filename,title,pages,extracted_text FROM pdfs WHERE id=?",(pdf_id,)).fetchone()
    if not row: raise HTTPException(404,"未找到该 PDF")
    return dict(row)

class AskPDF(BaseModel):
    pdf_id:str
    question:str
    model:str="default"
    task:str="ask"

def model_config(alias):
    # Configure aliases in .env: AI_MODELS_JSON='{"default":{"base_url":"...","api_key":"...","model":"..."}}'
    try: configs=json.loads(os.getenv("AI_MODELS_JSON","{}"))
    except Exception: configs={}
    cfg=configs.get(alias) or configs.get("default")
    if not cfg: return None
    return cfg

async def call_ai(prompt, alias="default"):
    cfg=model_config(alias)
    if not cfg:
        raise HTTPException(503,"未配置该模型。请在 .env 中设置 AI_MODELS_JSON。")
    async with httpx.AsyncClient(timeout=120) as client:
        try:
            r=await client.post(cfg["base_url"].rstrip("/")+"/chat/completions",
              headers={"Authorization":"Bearer "+cfg["api_key"],"Content-Type":"application/json"},
              json={"model":cfg["model"],"messages":[{"role":"user","content":prompt}],"temperature":0.2})
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"],cfg["model"]
        except Exception as e: raise HTTPException(502,f"模型调用失败：{str(e)[:180]}")

@app.get("/api/models")
async def models():
    try: cfg=json.loads(os.getenv("AI_MODELS_JSON","{}"))
    except Exception: cfg={}
    return {"models":[{"id":k,"label":v.get("label",k),"model":v.get("model")} for k,v in cfg.items()]}

@app.post("/api/pdf/ask")
async def ask_pdf(req:AskPDF):
    with conn() as c: row=c.execute("SELECT title,extracted_text FROM pdfs WHERE id=?",(req.pdf_id,)).fetchone()
    if not row: raise HTTPException(404,"未找到 PDF")
    text=row["extracted_text"]
    # Bound context for first version; full-document retrieval will be added in the next iteration.
    context=text[:45000]
    prompt=f"""你是严谨的科研论文助手。请只根据给定论文内容回答；若文中没有依据，明确说无法从当前文本判断。引用页码标记（如[第 3 页]）。
论文标题：{row['title']}
用户任务：{req.question}
论文内容：
{context}"""
    answer,model=await call_ai(prompt,req.model)
    return {"answer":answer,"model":model}

class AIRequest(BaseModel):
    title:str=""
    abstract:str=""
    task:str="summary"
    text:str=""
    model:str="default"

@app.post("/api/ai")
async def ai(req:AIRequest):
    if req.task=="translate":
        prompt="请准确翻译以下科研文本为中文，保留术语、公式、单位和引用，不添加原文没有的信息：\n"+(req.text or req.abstract)
    else:
        prompt=f"""请用中文分析学术论文，区分事实与推断，不得编造。
标题：{req.title}
摘要：{req.abstract}
按研究问题、方法、结果、创新点、局限性、后续阅读问题组织答案。"""
    answer,model=await call_ai(prompt,req.model)
    return {"answer":answer,"model":model}

app.mount("/static",StaticFiles(directory=BASE/"static"),name="static")
