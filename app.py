"""
app.py  -  REST API ครอบ matcher (engine แบบ data-driven)

รัน:  uvicorn app:app --reload --port 8000
  POST /map        {"text": "..."}        -> matches (decision/confidence/candidates) + oov
  POST /map/batch  {"texts": ["...", ...]}
  GET  /warnings                           -> collision/ปัญหาที่เจอตอน build
  GET  /health
"""
from contextlib import asynccontextmanager
from fastapi import FastAPI
from pydantic import BaseModel
from matcher import Engine, Config

WORDLIST = "data/wordlist.csv"
ALIASES_EXTRA = "data/aliases_extra.csv"      # ไฟล์ที่ ops เป็นเจ้าของ
_engine: Engine | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _engine
    _engine = Engine(WORDLIST, ALIASES_EXTRA, Config())   # โหลด+validate ครั้งเดียว
    yield


app = FastAPI(title="Keyword Mapping API", lifespan=lifespan)


class MapIn(BaseModel):
    text: str


class BatchIn(BaseModel):
    texts: list[str]


def _run(text: str):
    ms = _engine.match(text)
    return {
        "text": text,
        "matches": [m.to_dict() for m in ms],
        "oov": _engine.find_oov(text, ms),       # ตัวย่อที่ยังไม่รู้จัก -> ขยาย wordlist
    }


@app.get("/health")
def health():
    return {"status": "ok", "entries": len(_engine.entries),
            "warnings": len(_engine.warnings)}


@app.get("/warnings")
def warnings():
    return {"warnings": _engine.warnings}


@app.post("/map")
def map_text(body: MapIn):
    return _run(body.text)


@app.post("/map/batch")
def map_batch(body: BatchIn):
    return {"results": [_run(t) for t in body.texts]}
