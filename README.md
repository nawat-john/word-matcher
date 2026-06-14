# word-matcher

เอนจินจับคู่คำย่อ/ศัพท์เฉพาะ (keyword mapping) แบบ **data-driven** สำหรับงานพิจารณารับประกัน (underwriting) ทางการแพทย์ ภาษาไทย–อังกฤษ

รับข้อความอิสระ เช่น memo `"รับ life+50%EM:HT,DLP,OW"` แล้วค้นหาคำย่อ/alias ที่รู้จัก จับคู่ไปยัง entry ในพจนานุกรม พร้อม **คำตัดสิน** (`auto` / `review`) และ **คะแนนความเชื่อมั่น** ของแต่ละการจับคู่

> ความรู้เรื่องโรค/คำย่อ/รูปแปร อยู่ใน **ไฟล์ข้อมูล** (`data/*.csv`) ทั้งหมด — ไม่มี logic เฉพาะเคสในโค้ด

## ติดตั้ง

```bash
python -m venv .venv
.venv\Scripts\Activate.ps1        # Windows PowerShell
# source .venv/bin/activate       # macOS / Linux
pip install -r requirements.txt
```

ต้องใช้ Python 3.10+ (โค้ดใช้ syntax เช่น `list[Entry]`, `Engine | None`)

## ใช้งาน

### รัน demo + รายงานปัญหาตอน build

```bash
python matcher.py data/wordlist.csv
```

จะพิมพ์ build warnings (collision / alias เสี่ยง) แล้วตามด้วยตัวอย่างการจับคู่

### รัน REST API

```bash
uvicorn app:app --reload --port 8000
```

| Method | Path          | Body                       | คืนค่า                                   |
| ------ | ------------- | -------------------------- | ---------------------------------------- |
| POST   | `/map`        | `{"text": "..."}`          | matches (decision/confidence/candidates) + oov |
| POST   | `/map/batch`  | `{"texts": ["...", ...]}`  | ผลของแต่ละข้อความ                         |
| GET    | `/warnings`   | –                          | ปัญหา collision/alias ที่เจอตอน build     |
| GET    | `/health`     | –                          | สถานะ + จำนวน entries / warnings          |

ตัวอย่าง:

```bash
curl -X POST http://localhost:8000/map -H "Content-Type: application/json" -d "{\"text\": \"รับ life+50%EM:HT,DLP,OW\"}"
```

## โครงสร้าง

```
matcher.py            เอนจินหลัก: Engine, Config, normalize, Match/Candidate
app.py                REST API (FastAPI) ครอบ Engine
data/wordlist.csv     พจนานุกรมหลัก  (ตัวย่อ, ความหมาย, คำเต็ม)
data/aliases_extra.csv  alias เพิ่มเติมที่ ops เป็นเจ้าของ (typo/รูปแปร/synonym)
data/testset.csv      ข้อความตัวอย่างจริง (MEMO, MEMO_MESSAGE) — ไว้ทดสอบด้วยตนเอง
```

## วิธีทำงาน (3 ขั้น)

1. **Candidate generation** — exact / phrase / fuzzy (rapidfuzz) / Thai-substring
2. **Scoring** — similarity 0..1
3. **Decision policy** — `_decide` ตัดสิน `auto` หรือ `review` ตาม threshold ใน `Config`

หลักการสำคัญ:

- **กำกวมไม่เดา** — key ที่ชี้หลาย entry คืน candidate ทั้งหมด + ตั้งเป็น `review`
- **collision รายงานตอน build** ไม่พังเงียบตอน match (ดู `GET /warnings`)
- **OOV discovery** — token ที่หน้าตาเหมือนคำย่อแต่จับไม่ได้ ถูกรายงานเป็นตัวเลือกขยาย wordlist
- **threshold = นโยบายความเสี่ยง** ปรับผ่าน `Config` ไม่ใช่ hardcode รายเคส

## เพิ่ม/แก้คำศัพท์

- คำย่อ/ความหมายใหม่ → เพิ่มแถวใน **`data/wordlist.csv`** (คอลัมน์: ตัวย่อ, ความหมาย, คำเต็ม; ตัวย่อหลายตัวคั่นด้วย `,`)
- typo / รูปสะกด / synonym / รูปแปร ของ entry เดิม → เพิ่มใน **`data/aliases_extra.csv`**
  คอลัมน์: `alias, entry_key, type, note` โดย `entry_key` ต้องตรงกับ alias หลัก (ตัวแรก) ของแถวที่มีอยู่แล้วใน `wordlist.csv`
  ถ้า `entry_key` ไม่พบ ระบบจะบันทึกเป็น warning (ไม่ใช้ alias นั้น) ไม่ล้มเงียบ

## หมายเหตุ

ยังไม่มี test runner / linter ตั้งไว้ — `data/testset.csv` เป็นข้อมูลอินพุตจริง ไม่ใช่ชุดทดสอบอัตโนมัติ
