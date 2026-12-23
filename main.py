import os
import json
import re
import calendar
import asyncio
import pytz
from google.oauth2 import service_account
from googleapiclient.discovery import build

from typing import Optional
from fastapi.middleware.cors import CORSMiddleware
from fastapi import FastAPI, HTTPException, Depends, Request
from pydantic import BaseModel
from datetime import datetime, timedelta
from sqlalchemy import create_engine, Column, Integer, String, DateTime, text
from sqlalchemy.orm import sessionmaker, declarative_base, Session

# ==========================================
# ★ Google Calendar API 設定
# ==========================================
CALENDAR_ID = os.getenv("CALENDAR_ID")
google_creds_str = os.getenv("GOOGLE_CREDENTIALS_JSON")

calendar_service = None
if google_creds_str:
    try:
        creds_dict = json.loads(google_creds_str)
        SCOPES = ['https://www.googleapis.com/auth/calendar']
        creds = service_account.Credentials.from_service_account_info(creds_dict, scopes=SCOPES)
        calendar_service = build('calendar', 'v3', credentials=creds)
        print("Google Calendar 授權成功！")
    except Exception as e:
        print(f"Google Calendar 授權失敗: {e}")

def get_google_calendar_events(max_results=2500):
    if not calendar_service or not CALENDAR_ID:
        return []
    try:
        today = datetime.now()
        first_day = today.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        time_min_str = first_day.isoformat() + 'Z'

        end_day = first_day + timedelta(days=90)
        time_max_str = end_day.isoformat() + 'Z'

        events_result = calendar_service.events().list(
            calendarId=CALENDAR_ID,
            timeMin=time_min_str,
            timeMax=time_max_str,
            maxResults=max_results,
            singleEvents=True,
            orderBy='startTime'
        ).execute()

        events = events_result.get('items', [])
        parsed_events = []

        for event in events:
            summary = event.get('summary', '').strip()
            start_info = event['start']
            end_info = event['end']

            if 'dateTime' in start_info:
                start_dt = datetime.strptime(start_info['dateTime'][:19], "%Y-%m-%dT%H:%M:%S")
                end_dt = datetime.strptime(end_info['dateTime'][:19], "%Y-%m-%dT%H:%M:%S")
                is_full_day = False
            else:
                start_dt = datetime.strptime(start_info['date'], "%Y-%m-%d")
                end_dt = datetime.strptime(end_info['date'], "%Y-%m-%d")
                is_full_day = True

            parsed_events.append({
                "id": event['id'],
                "summary": summary,
                "start_time": start_dt,
                "end_time": end_dt,
                "is_full_day": is_full_day,
                "description": event.get('description', '')
            })
        return parsed_events
    except Exception as e:
        print(f"讀取 Google 日曆失敗: {e}")
        return []

def update_google_calendar_event(event_id: str, new_summary: str, end_time: datetime, description: str = ""):
    if not calendar_service or not CALENDAR_ID:
        return
    try:
        event_obj = calendar_service.events().get(calendarId=CALENDAR_ID, eventId=event_id).execute()
        event_obj['summary'] = new_summary
        event_obj['description'] = description

        if 'dateTime' in event_obj['end']:
            event_obj['end']['dateTime'] = end_time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
            event_obj['end']['timeZone'] = 'Asia/Taipei'
        calendar_service.events().update(calendarId=CALENDAR_ID, eventId=event_id, body=event_obj).execute()
    except Exception as e:
        print(f"更新 Google 日曆失敗: {e}")

# ★ 升級版：直接用 event_id 精準恢復事件，不再用時間模糊搜尋
def revert_google_calendar_event_by_id(event_id: str, start_time: datetime):
    if not calendar_service or not CALENDAR_ID:
        return
    try:
        event_obj = calendar_service.events().get(calendarId=CALENDAR_ID, eventId=event_id).execute()

        time_str = start_time.strftime("%H:%M")
        event_obj['summary'] = time_str
        event_obj['description'] = ""

        default_end = start_time + timedelta(hours=1)
        if 'dateTime' in event_obj['end']:
            event_obj['end']['dateTime'] = default_end.strftime("%Y-%m-%dT%H:%M:%S+08:00")
            event_obj['end']['timeZone'] = 'Asia/Taipei'

        calendar_service.events().update(calendarId=CALENDAR_ID, eventId=event_id, body=event_obj).execute()
    except Exception as e:
        print(f"精準恢復 Google 日曆失敗 (Event ID: {event_id}): {e}")
        revert_google_calendar_event_fallback(start_time)

def revert_google_calendar_event_fallback(start_time: datetime):
    if not calendar_service or not CALENDAR_ID:
        return
    try:
        events = get_google_calendar_events()
        for ge in events:
            time_diff = abs((ge['start_time'] - start_time).total_seconds())
            if time_diff < 60 and not ge['is_full_day']:
                event_id = ge['id']
                event_obj = calendar_service.events().get(calendarId=CALENDAR_ID, eventId=event_id).execute()
                time_str = start_time.strftime("%H:%M")
                event_obj['summary'] = time_str
                event_obj['description'] = ""
                default_end = start_time + timedelta(hours=1)
                if 'dateTime' in event_obj['end']:
                    event_obj['end']['dateTime'] = default_end.strftime("%Y-%m-%dT%H:%M:%S+08:00")
                calendar_service.events().update(calendarId=CALENDAR_ID, eventId=event_id, body=event_obj).execute()
                break
    except Exception as e:
        print(f"備用恢復 Google 日曆失敗: {e}")

# ==========================================
# 1. 資料庫設定
# ==========================================
SQLALCHEMY_DATABASE_URL = "postgresql+psycopg2://postgres.sugdvdzopuvoronneugd:Lun09260616!@aws-1-ap-northeast-1.pooler.supabase.com:6543/postgres"
engine = create_engine(SQLALCHEMY_DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

class BookingDB(Base):
    __tablename__ = "bookings"
    id = Column(Integer, primary_key=True, index=True)
    user_name = Column(String, index=True)
    user_phone = Column(String)
    service_name = Column(String, default="美甲預約")
    service_type = Column(String, nullable=True)
    remittance_last_5 = Column(String, nullable=True)
    start_time = Column(DateTime)
    end_time = Column(DateTime)
    created_at = Column(DateTime, default=datetime.now)
    payment_status = Column(String, default="待匯款")
    google_event_id = Column(String, nullable=True)

class VipDB(Base):
    __tablename__ = "vips"
    id = Column(Integer, primary_key=True, index=True)
    user_name = Column(String)
    user_phone = Column(String)

class RegularDB(Base):
    __tablename__ = "regulars"
    id = Column(Integer, primary_key=True, index=True)
    user_name = Column(String, index=True)
    user_phone = Column(String, nullable=True)
    added_at = Column(DateTime, default=datetime.now)

class ActionLogDB(Base):
    __tablename__ = "action_logs"
    id = Column(Integer, primary_key=True, index=True)
    action_type = Column(String)
    user_name = Column(String)
    user_phone = Column(String)
    target_time = Column(DateTime)
    action_time = Column(DateTime, default=datetime.now)
    details = Column(String, nullable=True)

class BlacklistDB(Base):
    __tablename__ = "blacklist"
    id = Column(Integer, primary_key=True, index=True)
    user_phone = Column(String, nullable=True)
    user_name = Column(String, nullable=True)
    reason = Column(String, nullable=True)
    added_at = Column(DateTime, default=datetime.now)

Base.metadata.create_all(bind=engine)

# ==========================================
# ★ 名稱清理與別名比對規則
# ==========================================
SERVICE_AND_NOTE_KEYWORDS = [
    "已付訂金", "已付訂", "已匯款", "已匯", "已付", "未付訂", "未匯款", "未付", "付訂金", "付訂", "訂金", "稍候", "稍後",
    "手部足部", "手足保養", "手部保養", "足部保養", "手部光療", "足部光療", "手部凝膠", "足部凝膠",
    "私密處除毛", "臉部保養", "臉部除毛", "全身除毛", "熱蠟除毛",
    "手+足", "手＋足", "手足", "手部", "足部", "臉部", "私密處", "腋下", "小腿", "大腿", "手臂", "背部",
    "卸甲續作", "純卸甲", "卸甲", "延甲", "延長", "補甲", "單色", "造型", "保養", "美甲", "美睫", "霧眉", "除毛", "熱蠟", "角蛋白", "光療", "凝膠",
    "新客", "熟客", "介紹", "取消", "改期"
]

IGNORED_NON_CLIENT_NAMES = {
    "VIP客戶", "美甲預約", "已被預約", "可預約", "店休日", "休息", "公休", "店休", "休假"
}

MASK_CHARS = r'[Oo0○〇◯Xx\*？\?]'

def clean_vip_name(raw_name: str) -> str:
    return raw_name.split("(")[0].split("（")[0].strip()

def normalize_phone(raw_phone: Optional[str]) -> str:
    if not raw_phone:
        return ""
    return re.sub(r'\D', '', raw_phone)

def extract_name_from_summary(summary: str) -> str:
    if not summary:
        return ""
    s = summary.strip()
    # 1. 去掉開頭時間與 v/b 標記
    s = re.sub(r'^[vVbB]\s+', '', s)
    s = re.sub(r'^\d{1,2}\s*[:：]\s*\d{2}\s*', '', s)
    s = re.sub(r'^[vVbB]\s+', '', s)
    # 2. 去掉括號、末5碼、電話、金額之後的內容
    s = re.split(r'[\(（]|末\s*5|09\d{2}|\$', s)[0].strip()
    # 3. 處理空白分隔（保留雙字純英文名如 Amy Lin，其餘取第一段）
    parts = s.split()
    if len(parts) > 1:
        if re.fullmatch(r'[a-zA-Z]+', parts[0]) and re.fullmatch(r'[a-zA-Z]+', parts[1]):
            s = parts[0] + " " + parts[1]
        else:
            s = parts[0]
    # 4. 去掉緊接中文字前的單一英文字母代號（如 b李采潔、v柳芷庭、V欣潔）
    s = re.sub(r'^[a-zA-Z](?=[\u4e00-\u9fa5])', '', s)
    # 5. 反覆去掉尾巴黏著的人數（三位/2位/+1）與服務部位／付款狀態
    kw_pattern = '|'.join(re.escape(k) for k in sorted(SERVICE_AND_NOTE_KEYWORDS, key=len, reverse=True))
    while True:
        prev = s
        s = re.sub(r'([一二兩三四五六七八九十\d]+[位人組]|\+\d+)$', '', s).strip()
        s = re.sub(rf'({kw_pattern})$', '', s).strip()
        s = re.sub(r'[^\u4e00-\u9fa5a-zA-Z0-9○〇◯]+$', '', s).strip()
        if s == prev:
            break
    # 6. 去掉開頭雜訊符號
    s = re.sub(r'^[^\u4e00-\u9fa5a-zA-Z]+', '', s).strip()
    return s

def single_alias_matches(alias: str, input_name: str) -> bool:
    a = alias.strip()
    inp = input_name.strip()
    if not a or not inp:
        return False
    if a.lower() == inp.lower():
        return True
    # 含中文字且有遮罩字元（如 伍O萱、陳XX）時，將遮罩字元視為任意 1 字
    if re.search(r'[\u4e00-\u9fa5]', a) and re.search(MASK_CHARS, a):
        parts = re.split(MASK_CHARS, a)
        pattern = '^' + '.'.join(re.escape(p) for p in parts) + '$'
        if re.fullmatch(pattern, inp, flags=re.IGNORECASE):
            return True
    return False

def name_matches_regular(db_name: str, input_name: str) -> bool:
    aliases = [x.strip() for x in re.split(r'[/／,，、]+', db_name or '') if x.strip()]
    return any(single_alias_matches(a, input_name) for a in aliases)

def upgrade_db_schema():
    db = SessionLocal()
    queries = [
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS service_type VARCHAR;",
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS remittance_last_5 VARCHAR;",
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP;",
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS payment_status VARCHAR DEFAULT '待匯款';",
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS google_event_id VARCHAR;",
        "ALTER TABLE vips DROP CONSTRAINT IF EXISTS vips_user_phone_key;",
        "DROP INDEX IF EXISTS ix_vips_user_phone;",
        "ALTER TABLE blacklist DROP CONSTRAINT IF EXISTS blacklist_user_phone_key;",
        "DROP INDEX IF EXISTS ix_blacklist_user_phone;"
    ]
    for q in queries:
        try:
            db.execute(text(q))
            db.commit()
        except Exception as e:
            db.rollback()
    db.close()

# ★ 首次啟用自動把資料庫既有的舊客與 VIP 帶入熟客白名單
def seed_regulars_if_empty():
    db = SessionLocal()
    try:
        if db.query(RegularDB).count() > 0:
            return
        reg_by_key = {}
        for b in db.query(BookingDB).all():
            c_name = extract_name_from_summary(b.user_name)
            c_phone = normalize_phone(b.user_phone) or None
            if not c_name or c_name in IGNORED_NON_CLIENT_NAMES:
                continue
            key = c_name.lower()
            if key not in reg_by_key:
                reg_by_key[key] = (c_name, c_phone)
            elif c_phone and not reg_by_key[key][1]:
                reg_by_key[key] = (reg_by_key[key][0], c_phone)

        for v in db.query(VipDB).all():
            c_name = extract_name_from_summary(v.user_name)
            c_phone = normalize_phone(v.user_phone) or None
            if not c_name or c_name in IGNORED_NON_CLIENT_NAMES:
                continue
            key = c_name.lower()
            if key not in reg_by_key:
                reg_by_key[key] = (c_name, c_phone)
            elif c_phone and not reg_by_key[key][1]:
                reg_by_key[key] = (reg_by_key[key][0], c_phone)

        for name, phone in reg_by_key.values():
            db.add(RegularDB(user_name=name, user_phone=phone))
        db.commit()
    except Exception as e:
        print(f"初始化熟客白名單失敗: {e}")
        db.rollback()
    finally:
        db.close()

upgrade_db_schema()
seed_regulars_if_empty()

DEFAULT_DURATION = 120
BUFFER_TIME = 15
BOSS_PWD = "8888"

class BookingCreate(BaseModel):
    user_name: str
    user_phone: str
    service_type: str
    remittance_last_5: str
    start_time: datetime

class VipCreate(BaseModel):
    user_name: str
    user_phone: Optional[str] = None

class RegularCreate(BaseModel):
    user_name: str
    user_phone: Optional[str] = None

class RegularUpdate(BaseModel):
    user_name: str
    user_phone: Optional[str] = None

class RegularVerify(BaseModel):
    user_name: str
    user_phone: str

class BlacklistCreate(BaseModel):
    user_name: Optional[str] = None
    user_phone: Optional[str] = None
    reason: Optional[str] = None

app = FastAPI(title="單人美甲工作室 - 熟客白名單＋精準防誤殺版")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# --- 共用函式 ---
def is_blacklisted(user_phone: str, user_name: str, db: Session) -> bool:
    clean_name = clean_vip_name(user_name) if user_name else ""
    clean_phone = normalize_phone(user_phone)

    bl_records = db.query(BlacklistDB).all()
    for b in bl_records:
        if b.user_name and clean_name and clean_vip_name(b.user_name).lower() == clean_name.lower():
            return True
        if b.user_phone and clean_phone and normalize_phone(b.user_phone) == clean_phone:
            return True
    return False

# ★ 熟客白名單驗證：支援 `/` 別名、英文不分大小寫、遮罩名（如 伍O萱）與首次登入自動綁定
def check_is_regular(user_phone: str, user_name: str, db: Session, auto_bind: bool = True) -> bool:
    clean_name = clean_vip_name(user_name) if user_name else ""
    clean_phone = normalize_phone(user_phone)
    if not clean_name or not clean_phone:
        return False

    regulars = db.query(RegularDB).all()
    for r in regulars:
        if not r.user_name:
            continue
        r_phone = normalize_phone(r.user_phone)

        if name_matches_regular(r.user_name, clean_name):
            if r_phone and r_phone == clean_phone:
                if auto_bind:
                    existing_aliases = [x.strip().lower() for x in re.split(r'[/／,，、]+', r.user_name) if x.strip()]
                    if clean_name.lower() not in existing_aliases:
                        r.user_name = f"{r.user_name}/{clean_name}"
                        db.commit()
                return True

            if not r_phone:
                if auto_bind:
                    r.user_phone = clean_phone
                    existing_aliases = [x.strip().lower() for x in re.split(r'[/／,，、]+', r.user_name) if x.strip()]
                    if clean_name.lower() not in existing_aliases:
                        r.user_name = f"{r.user_name}/{clean_name}"
                    db.commit()
                return True

    return False

def ensure_in_regulars(db: Session, raw_name: str, raw_phone: Optional[str]):
    clean_name = extract_name_from_summary(raw_name)
    clean_phone = normalize_phone(raw_phone) or None
    if not clean_name or clean_name in IGNORED_NON_CLIENT_NAMES:
        return
    for r in db.query(RegularDB).all():
        if name_matches_regular(r.user_name, clean_name):
            if clean_phone and not r.user_phone:
                r.user_phone = clean_phone
                db.commit()
            return
    db.add(RegularDB(user_name=clean_name, user_phone=clean_phone))
    db.commit()

def log_action(db: Session, action_type: str, name: str, phone: str, target_time: datetime, details: str = ""):
    try:
        new_log = ActionLogDB(
            action_type=action_type,
            user_name=name,
            user_phone=phone,
            target_time=target_time,
            action_time=datetime.now(),
            details=details
        )
        db.add(new_log)
        db.commit()
    except Exception as e:
        print(f"寫入日誌失敗: {e}")
        db.rollback()

def check_is_vip(user_phone: str, user_name: str, db: Session) -> bool:
    cleaned_input_name = clean_vip_name(user_name)
    if user_phone:
        existing_vip_by_phone = db.query(VipDB).filter(VipDB.user_phone == user_phone).first()
        if existing_vip_by_phone:
            clean_db_name = clean_vip_name(existing_vip_by_phone.user_name)
            if existing_vip_by_phone.user_name != clean_db_name:
                existing_vip_by_phone.user_name = clean_db_name
                db.commit()
            if existing_vip_by_phone.user_name == "VIP客戶" and cleaned_input_name != "VIP客戶":
                existing_vip_by_phone.user_name = cleaned_input_name
                db.commit()
            return True
    if cleaned_input_name != "VIP客戶":
        all_vips = db.query(VipDB).all()
        for vip in all_vips:
            if clean_vip_name(vip.user_name).lower() == cleaned_input_name.lower():
                if not vip.user_phone and user_phone:
                    vip.user_phone = user_phone
                    db.commit()
                return True
    if not calendar_service or not CALENDAR_ID: return False
    try:
        events_result = calendar_service.events().list(
            calendarId=CALENDAR_ID, q=user_phone, maxResults=30, singleEvents=True
        ).execute()
        events = events_result.get('items', [])
        for event in events:
            summary = event.get('summary', '').strip()
            if re.search(r'(^|\s|\d)[vV]([\s\d\u4e00-\u9fa5]|$)', summary):
                new_vip = VipDB(user_name=cleaned_input_name, user_phone=user_phone)
                db.add(new_vip)
                db.commit()
                return True
        if cleaned_input_name != "VIP客戶":
            events_result_name = calendar_service.events().list(
                calendarId=CALENDAR_ID, q=cleaned_input_name, maxResults=30, singleEvents=True
            ).execute()
            events_name = events_result_name.get('items', [])
            for event in events_name:
                summary = event.get('summary', '').strip()
                if re.search(r'(^|\s|\d)[vV]([\s\d\u4e00-\u9fa5]|$)', summary):
                    new_vip = VipDB(user_name=cleaned_input_name, user_phone=user_phone)
                    db.add(new_vip)
                    db.commit()
                    return True
        return False
    except Exception as e:
        return False

def get_event_status(summary, start_time):
    summary = summary.strip()
    if not summary:
        return "PRIVATE"
    if any(k in summary for k in ["休息", "休假", "外出", "私人", "店休", "吃飯", "保留", "不開放"]):
        return "PRIVATE"
    summary_lower = summary.lower()
    if re.fullmatch(r'^[0-9:：.\s]+$', summary) or any(k in summary_lower for k in ["可預約", "開放", "空檔", "open"]):
        return "OPEN"
    if not bool(re.search(r'[a-zA-Z0-9\u4e00-\u9fa5]', summary)):
        return "PRIVATE"
    return "BOOKED"

async def auto_cancel_unpaid_bookings():
    while True:
        try:
            db = SessionLocal()
            three_days_ago = datetime.now() - timedelta(days=3)
            expired_bookings = db.query(BookingDB).filter(
                BookingDB.payment_status == "待匯款",
                BookingDB.created_at <= three_days_ago,
                BookingDB.start_time > datetime.now()
            ).all()
            for b in expired_bookings:
                target_start = b.start_time
                target_event_id = b.google_event_id

                log_action(db, "系統取消", b.user_name, b.user_phone, b.start_time, "超過72小時未匯款自動取消")
                db.delete(b)
                db.commit()

                if target_event_id:
                    revert_google_calendar_event_by_id(target_event_id, target_start)
                else:
                    revert_google_calendar_event_fallback(target_start)
            db.close()
        except Exception as e:
            print(f"自動巡邏發生錯誤: {e}")
        await asyncio.sleep(3600)

@app.on_event("startup")
async def startup_event():
    asyncio.create_task(auto_cancel_unpaid_bookings())

@app.get("/")
@app.head("/")
def read_root():
    return {"message": "系統運行中：熟客白名單與精準防誤刪機制已上線！"}

# ==========================================
# ★ 熟客進站登入驗證 API
# ==========================================
@app.post("/api/verify-regular")
def verify_regular(payload: RegularVerify, db: Session = Depends(get_db)):
    user_name = clean_vip_name(payload.user_name)
    user_phone = normalize_phone(payload.user_phone)

    if not user_name or len(user_phone) < 8:
        raise HTTPException(status_code=400, detail="請輸入正確的姓名與手機號碼！")

    if is_blacklisted(user_phone, user_name, db):
        raise HTTPException(status_code=403, detail="很抱歉，系統暫時無法接受您的預約，如有疑問請聯絡老闆。")

    if not check_is_regular(user_phone, user_name, db, auto_bind=True):
        raise HTTPException(
            status_code=403,
            detail="目前僅開放熟客預約喔！若您是新客或熟客介紹的朋友，請先私訊官方 LINE 詢問預約。"
        )

    is_vip = check_is_vip(user_phone, user_name, db)
    return {
        "allowed": True,
        "user_name": user_name,
        "user_phone": user_phone,
        "is_vip": is_vip,
        "message": f"歡迎回來，{user_name}！"
    }

# ==========================================
# ★ 熟客白名單管理（老闆後台）
# ==========================================
@app.get("/api/admin/regulars")
def get_regulars(pwd: str, db: Session = Depends(get_db)):
    if pwd != BOSS_PWD: raise HTTPException(status_code=401)
    regs = db.query(RegularDB).order_by(RegularDB.added_at.desc()).all()
    return [
        {
            "id": r.id,
            "user_name": r.user_name,
            "user_phone": r.user_phone if r.user_phone else "尚未綁定（首次登入自動記錄）",
            "has_phone": bool(r.user_phone),
            "added_at": r.added_at.strftime("%Y/%m/%d") if r.added_at else ""
        }
        for r in regs
    ]

@app.post("/api/admin/regulars")
def add_regular(item: RegularCreate, pwd: str, db: Session = Depends(get_db)):
    if pwd != BOSS_PWD: raise HTTPException(status_code=401)
    clean_name = clean_vip_name(item.user_name)
    clean_phone = normalize_phone(item.user_phone) or None
    if not clean_name:
        raise HTTPException(status_code=400, detail="請填寫熟客姓名！")

    for r in db.query(RegularDB).all():
        if clean_vip_name(r.user_name).lower() == clean_name.lower():
            if clean_phone and not r.user_phone:
                r.user_phone = clean_phone
                db.commit()
                return {"message": f"熟客 {clean_name} 已存在，已為其補上手機號碼！"}
            if not clean_phone or normalize_phone(r.user_phone) == clean_phone:
                raise HTTPException(status_code=400, detail=f"{clean_name} 已經在熟客白名單中囉！")

    db.add(RegularDB(user_name=clean_name, user_phone=clean_phone))
    db.commit()
    return {"message": f"已將 {clean_name} 加入熟客白名單！"}

# ★ 新增：老闆手動編輯熟客姓名／別名（如 除毛師/林小美）或手機號碼
@app.put("/api/admin/regulars/{reg_id}")
def update_regular(reg_id: int, item: RegularUpdate, pwd: str, db: Session = Depends(get_db)):
    if pwd != BOSS_PWD: raise HTTPException(status_code=401)
    r = db.query(RegularDB).filter(RegularDB.id == reg_id).first()
    if not r: raise HTTPException(status_code=404, detail="找不到此熟客紀錄")

    new_name = clean_vip_name(item.user_name)
    new_phone = normalize_phone(item.user_phone) or None
    if not new_name:
        raise HTTPException(status_code=400, detail="姓名不可為空白！")

    r.user_name = new_name
    r.user_phone = new_phone
    db.commit()
    return {"message": f"已更新為「{new_name}」！"}

@app.delete("/api/admin/regulars/{reg_id}")
def delete_regular(reg_id: int, pwd: str, db: Session = Depends(get_db)):
    if pwd != BOSS_PWD: raise HTTPException(status_code=401)
    r = db.query(RegularDB).filter(RegularDB.id == reg_id).first()
    if not r: raise HTTPException(status_code=404)
    db.delete(r)
    db.commit()
    return {"message": "已從熟客白名單移除"}

@app.post("/api/sync-regulars")
def sync_regulars_from_history(pwd: str, db: Session = Depends(get_db)):
    if pwd != BOSS_PWD: raise HTTPException(status_code=401)
    try:
        # ★ 步驟 1：先自動清理並去重「既有名單」，同時保留手動設定的 `/` 別名
        existing_regs = db.query(RegularDB).order_by(RegularDB.id.asc()).all()
        reg_by_key = {}
        cleaned_count = 0
        added_count = 0
        updated_count = 0

        for r in existing_regs:
            raw_aliases = [x.strip() for x in re.split(r'[/／,，、]+', r.user_name or '') if x.strip()]
            cleaned_aliases = []
            for a in raw_aliases:
                ca = extract_name_from_summary(a)
                if ca and ca not in IGNORED_NON_CLIENT_NAMES and ca.lower() not in [x.lower() for x in cleaned_aliases]:
                    cleaned_aliases.append(ca)

            r_phone = normalize_phone(r.user_phone) or None
            if not cleaned_aliases:
                db.delete(r)
                cleaned_count += 1
                continue

            matched_record = next((reg_by_key[a.lower()] for a in cleaned_aliases if a.lower() in reg_by_key), None)
            if matched_record:
                if r_phone and not matched_record.user_phone:
                    matched_record.user_phone = r_phone
                    updated_count += 1
                db.delete(r)
                cleaned_count += 1
            else:
                new_joined = "/".join(cleaned_aliases)
                if r.user_name != new_joined:
                    r.user_name = new_joined
                    cleaned_count += 1
                for a in cleaned_aliases:
                    reg_by_key[a.lower()] = r

        def upsert_regular(raw_name: str, raw_phone: Optional[str]):
            nonlocal added_count, updated_count
            c_name = extract_name_from_summary(raw_name)
            c_phone = normalize_phone(raw_phone) or None
            if not c_name or c_name in IGNORED_NON_CLIENT_NAMES:
                return
            key = c_name.lower()
            if key in reg_by_key:
                if c_phone and not reg_by_key[key].user_phone:
                    reg_by_key[key].user_phone = c_phone
                    updated_count += 1
                return
            new_r = RegularDB(user_name=c_name, user_phone=c_phone)
            db.add(new_r)
            reg_by_key[key] = new_r
            added_count += 1

        # 來源 1：歷史預約紀錄
        for b in db.query(BookingDB).all():
            upsert_regular(b.user_name, b.user_phone)

        # 來源 2：VIP 名單
        for v in db.query(VipDB).all():
            upsert_regular(v.user_name, v.user_phone)

        # 來源 3：過去一年 Google 日曆已被預約的行程
        if calendar_service and CALENDAR_ID:
            one_year_ago = (datetime.now() - timedelta(days=365)).isoformat() + 'Z'
            events = calendar_service.events().list(
                calendarId=CALENDAR_ID, timeMin=one_year_ago, maxResults=2500, singleEvents=True
            ).execute().get('items', [])
            for event in events:
                if 'dateTime' not in event.get('start', {}):
                    continue
                summary = event.get('summary', '').strip()
                desc = event.get('description', '')
                if get_event_status(summary, None) != "BOOKED":
                    continue
                extracted_name = extract_name_from_summary(summary)
                phone_match = re.search(r'09\d{2}[-\s]?\d{3}[-\s]?\d{3}', summary + " " + desc)
                extracted_phone = phone_match.group(0) if phone_match else None
                upsert_regular(extracted_name, extracted_phone)

        db.commit()
        return {"message": f"整理與匯入完成！自動清理了 {cleaned_count} 筆雜訊／重複、新增 {added_count} 位熟客、補齊 {updated_count} 筆電話。"}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"同步失敗：{str(e)}")

@app.get("/check-vip/{phone}")
def api_check_vip(phone: str, name: str = "VIP客戶", db: Session = Depends(get_db)):
    is_vip = check_is_vip(phone.strip(), name.strip(), db)
    return {"is_vip": is_vip}

# ==========================================
# ★ VIP 管理
# ==========================================
@app.get("/api/vips")
def get_vips(pwd: str, db: Session = Depends(get_db)):
    if pwd != BOSS_PWD: raise HTTPException(status_code=401)
    vips = db.query(VipDB).all()
    result = []
    seen_names = set()
    for v in vips:
        clean_name = clean_vip_name(v.user_name)
        if clean_name not in seen_names:
            seen_names.add(clean_name)
            result.append({"user_name": clean_name, "user_phone": v.user_phone if v.user_phone else "尚未提供電話"})
    return result

@app.post("/api/vips")
def add_vip(vip: VipCreate, pwd: str, db: Session = Depends(get_db)):
    if pwd != BOSS_PWD: raise HTTPException(status_code=401)
    clean_name = clean_vip_name(vip.user_name)
    clean_phone = None
    try:
        existing_by_name = db.query(VipDB).all()
        for v in existing_by_name:
            if clean_vip_name(v.user_name).lower() == clean_name.lower():
                if vip.user_phone and not v.user_phone:
                    clean_phone = re.sub(r'\D', '', vip.user_phone)
                    v.user_phone = clean_phone
                    db.commit()
                    ensure_in_regulars(db, clean_name, clean_phone)
                    return {"message": f"此 VIP ({clean_name}) 已存在，已為其補上電話！"}
                raise HTTPException(status_code=400, detail="此 VIP 名字已經存在名單中囉！")
        if vip.user_phone:
            clean_phone = re.sub(r'\D', '', vip.user_phone)
            exist = db.query(VipDB).filter(VipDB.user_phone == clean_phone).first()
            if exist: raise HTTPException(status_code=400, detail="此電話已經在 VIP 名單囉！")
        new_vip = VipDB(user_name=clean_name, user_phone=clean_phone)
        db.add(new_vip)
        db.commit()
        ensure_in_regulars(db, clean_name, clean_phone)
        return {"message": "新增 VIP 成功！"}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"內部錯誤：{str(e)}")

@app.delete("/api/vips/{name}")
def delete_vip(name: str, pwd: str, db: Session = Depends(get_db)):
    if pwd != BOSS_PWD: raise HTTPException(status_code=401)
    target_name = clean_vip_name(name)
    all_vips = db.query(VipDB).all()
    deleted = False
    for v in all_vips:
        if clean_vip_name(v.user_name).lower() == target_name.lower():
            db.delete(v)
            deleted = True
    if not deleted: raise HTTPException(status_code=404)
    db.commit()
    return {"message": "已移除 VIP"}

@app.post("/api/sync-vips")
def sync_vips_from_calendar(pwd: str, db: Session = Depends(get_db)):
    if pwd != BOSS_PWD: raise HTTPException(status_code=401)
    if not calendar_service or not CALENDAR_ID: raise HTTPException(status_code=500)
    try:
        one_year_ago = (datetime.now() - timedelta(days=365)).isoformat() + 'Z'
        events = calendar_service.events().list(calendarId=CALENDAR_ID, timeMin=one_year_ago, maxResults=2000, singleEvents=True).execute().get('items', [])
        added_count = 0
        all_db_vips = db.query(VipDB).all()
        existing_names = {clean_vip_name(v.user_name).lower() for v in all_db_vips}
        existing_phones = {v.user_phone for v in all_db_vips if v.user_phone}
        for event in events:
            summary = event.get('summary', '').strip()
            desc = event.get('description', '')
            if re.search(r'(^|\s|\d)[vV]([\s\d\u4e00-\u9fa5]|$)', summary):
                clean_name = extract_name_from_summary(summary)
                if not clean_name or clean_name in IGNORED_NON_CLIENT_NAMES: continue
                phone_match = re.search(r'09\d{2}[-\s]?\d{3}[-\s]?\d{3}', summary + " " + desc)
                clean_phone = re.sub(r'\D', '', phone_match.group(0)) if phone_match else None
                if clean_name.lower() in existing_names:
                    if clean_phone and clean_phone not in existing_phones:
                        target_vip = db.query(VipDB).filter(VipDB.user_name.like(f"{clean_name}%")).first()
                        if target_vip and not target_vip.user_phone:
                            target_vip.user_phone = clean_phone
                            existing_phones.add(clean_phone)
                    continue
                if clean_phone and clean_phone in existing_phones: continue
                db.add(VipDB(user_name=clean_name, user_phone=clean_phone))
                db.commit()
                ensure_in_regulars(db, clean_name, clean_phone)
                existing_names.add(clean_name.lower())
                if clean_phone: existing_phones.add(clean_phone)
                added_count += 1
        return {"message": f"同步完成！自動清理並新增了 {added_count} 位全新 VIP。"}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))

# ==========================================
# ★ 黑名單與日誌管理
# ==========================================
@app.get("/api/admin/logs")
def get_action_logs(pwd: str, limit: int = 50, db: Session = Depends(get_db)):
    if pwd != BOSS_PWD: raise HTTPException(status_code=401)
    logs = db.query(ActionLogDB).order_by(ActionLogDB.action_time.desc()).limit(limit).all()
    res = []
    for l in logs:
        res.append({
            "action_type": l.action_type,
            "user_name": l.user_name,
            "user_phone": l.user_phone,
            "target_time": l.target_time.strftime("%m/%d %H:%M"),
            "action_time": l.action_time.strftime("%m/%d %H:%M"),
            "details": l.details
        })
    return res

@app.get("/api/admin/blacklist")
def get_blacklist(pwd: str, db: Session = Depends(get_db)):
    if pwd != BOSS_PWD: raise HTTPException(status_code=401)
    bl = db.query(BlacklistDB).order_by(BlacklistDB.added_at.desc()).all()
    return [{"id": b.id, "user_phone": b.user_phone, "user_name": b.user_name, "reason": b.reason, "added_at": b.added_at.strftime("%Y/%m/%d")} for b in bl]

@app.post("/api/admin/blacklist")
def add_blacklist(item: BlacklistCreate, pwd: str, db: Session = Depends(get_db)):
    if pwd != BOSS_PWD: raise HTTPException(status_code=401)
    if not item.user_name and not item.user_phone:
        raise HTTPException(status_code=400, detail="姓名和電話至少需要填寫一項！")
    clean_phone = re.sub(r'\D', '', item.user_phone) if item.user_phone else None
    clean_name = clean_vip_name(item.user_name) if item.user_name else None
    new_bl = BlacklistDB(user_phone=clean_phone, user_name=clean_name, reason=item.reason)
    db.add(new_bl)
    db.commit()
    return {"message": "已加入黑名單"}

@app.delete("/api/admin/blacklist/{bl_id}")
def remove_blacklist(bl_id: int, pwd: str, db: Session = Depends(get_db)):
    if pwd != BOSS_PWD: raise HTTPException(status_code=401)
    bl = db.query(BlacklistDB).filter(BlacklistDB.id == bl_id).first()
    if not bl: raise HTTPException(status_code=404)
    db.delete(bl)
    db.commit()
    return {"message": "已從黑名單移除"}

# ==========================================
# ★ 預約相關
# ==========================================
@app.get("/api/admin/bookings")
def get_admin_bookings(pwd: str, db: Session = Depends(get_db)):
    if pwd != BOSS_PWD: raise HTTPException(status_code=401)
    bookings = db.query(BookingDB).filter(BookingDB.start_time > datetime.now()).order_by(BookingDB.start_time).all()
    res = []
    for b in bookings:
        res.append({
            "id": b.id, "user_name": b.user_name, "user_phone": b.user_phone,
            "service_type": b.service_type, "remittance_last_5": b.remittance_last_5,
            "start_time_display": b.start_time.strftime("%m/%d %H:%M"),
            "created_at_display": b.created_at.strftime("%m/%d %H:%M"),
            "created_at": b.created_at.isoformat(), "payment_status": b.payment_status,
            "google_event_id": b.google_event_id
        })
    return res

@app.put("/api/admin/bookings/{booking_id}/status")
def update_booking_status(booking_id: int, status: str, pwd: str, db: Session = Depends(get_db)):
    if pwd != BOSS_PWD: raise HTTPException(status_code=401)
    b = db.query(BookingDB).filter(BookingDB.id == booking_id).first()
    if not b: raise HTTPException(status_code=404)
    b.payment_status = status
    db.commit()
    return {"message": "狀態更新成功"}

@app.get("/daily-schedule")
def get_daily_schedule(date_str: str, db: Session = Depends(get_db)):
    try: target_date = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError: raise HTTPException(status_code=400)
    google_events = get_google_calendar_events()
    if any(ge for ge in google_events if ge['start_time'].date() == target_date and ge['is_full_day']):
        return {"date": date_str, "slots": []}
    schedule_result = []

    tz_taipei = pytz.timezone('Asia/Taipei')
    now_taipei = datetime.now(tz_taipei).replace(tzinfo=None)

    for ge in google_events:
        if ge['start_time'].date() == target_date and not ge['is_full_day']:
            time_str = ge['start_time'].strftime("%H:%M")
            status = get_event_status(ge['summary'], ge['start_time'])
            if status == "OPEN":
                if ge['start_time'] >= now_taipei:
                    schedule_result.append({"time": time_str, "status": "可預約", "reason": ""})
            elif status == "BOOKED":
                schedule_result.append({"time": time_str, "status": "不可預約", "reason": "已被預約"})
    schedule_result.sort(key=lambda x: x["time"])
    return {"date": date_str, "slots": schedule_result}

@app.get("/bookings")
def get_all_bookings(db: Session = Depends(get_db)):
    db_bookings = db.query(BookingDB).all()
    google_events = get_google_calendar_events()
    result = []
    gcal_status_map = {ge['start_time']: {"status": "FULL_DAY" if ge['is_full_day'] else get_event_status(ge['summary'], ge['start_time']), "summary": ge['summary'], "end_time": ge['end_time']} for ge in google_events}
    db_start_times = []
    for b in db_bookings:
        gcal_info = gcal_status_map.get(b.start_time)
        if gcal_info and gcal_info["status"] == "BOOKED":
            db_start_times.append(b.start_time)
            result.append({"id": b.id, "user_name": b.user_name, "user_phone": b.user_phone, "service_name": b.service_name, "service_type": b.service_type, "remittance_last_5": b.remittance_last_5, "start_time": b.start_time, "end_time": b.end_time})
    fake_id = -1
    for ge in google_events:
        if ge['start_time'] in db_start_times: continue
        status = gcal_status_map[ge['start_time']]["status"]
        if status == "FULL_DAY": user_name_display = "🏖️ 店休日"
        elif status == "OPEN": user_name_display = "✨ 可預約"
        elif status == "BOOKED": user_name_display = "已被預約"
        else: user_name_display = "🔒 休息"
        result.append({"id": fake_id, "user_name": user_name_display, "user_phone": "0000000000", "service_name": "美甲預約" if status == "BOOKED" else ge['summary'], "start_time": ge['start_time'], "end_time": ge['end_time']})
        fake_id -= 1
    return result

@app.post("/bookings")
def create_booking(booking: BookingCreate, db: Session = Depends(get_db)):
    user_phone = normalize_phone(booking.user_phone)
    user_name = clean_vip_name(booking.user_name)

    if is_blacklisted(user_phone, user_name, db):
        log_action(db, "拒絕預約", user_name, user_phone, booking.start_time, "觸發黑名單攔截")
        raise HTTPException(status_code=403, detail="很抱歉，系統暫時無法接受您的預約，如有疑問請聯絡老闆。")

    # ★ 後端熟客白名單檢查
    if not check_is_regular(user_phone, user_name, db, auto_bind=True):
        log_action(db, "拒絕預約", user_name, user_phone, booking.start_time, "非熟客白名單攔截")
        raise HTTPException(status_code=403, detail="目前僅開放熟客預約喔！若您是新客或熟客介紹的朋友，請先私訊官方 LINE 詢問預約。")

    booking_start_time = booking.start_time.replace(tzinfo=None)
    time_str = booking_start_time.strftime("%H:%M")

    is_vip = check_is_vip(user_phone, user_name, db)
    now = datetime.now()
    if now.month == 12: max_year, max_month = now.year + 1, 1
    else: max_year, max_month = now.year, now.month + 1
    max_allowed_date = datetime(max_year, max_month, calendar.monthrange(max_year, max_month)[1], 23, 59, 59)

    if booking_start_time > max_allowed_date and not is_vip:
        raise HTTPException(status_code=400, detail=f"目前僅開放預約至 {max_month} 月底喔！後續月份將於日後陸續開放，敬請見諒。")

    google_events = get_google_calendar_events()
    target_event = next((ge for ge in google_events if ge['start_time'] == booking_start_time and not ge['is_full_day']), None)

    if not target_event:
        raise HTTPException(status_code=400, detail="這個時段尚未開放，或剛剛被取消囉！請重新整理頁面。")

    current_status = get_event_status(target_event['summary'], target_event['start_time'])

    if current_status != "OPEN":
        raise HTTPException(status_code=400, detail="太可惜了！這個時段剛剛被其他客人搶先一步預約走了，請重新選擇其他時段喔！")

    target_event_id = target_event['id']

    calculated_end_time = booking_start_time + timedelta(minutes=(DEFAULT_DURATION + BUFFER_TIME))
    initial_payment_status = "待對帳" if re.search(r'\d{3,}', booking.remittance_last_5) else "待匯款"

    new_booking = BookingDB(
        user_name=user_name, user_phone=user_phone, service_name="美甲預約",
        service_type=booking.service_type, remittance_last_5=booking.remittance_last_5,
        start_time=booking_start_time, end_time=calculated_end_time,
        created_at=datetime.now(), payment_status=initial_payment_status,
        google_event_id=target_event_id
    )
    db.add(new_booking)
    db.commit()
    db.refresh(new_booking)

    vip_prefix = "V " if is_vip else ""
    new_summary = f"{vip_prefix}{time_str} {user_name} ({booking.service_type}) 末5:{booking.remittance_last_5}"
    new_description = f"📱 聯絡電話：{user_phone}\n💅 預約部位：{booking.service_type}\n💰 匯款末五碼：{booking.remittance_last_5}\n👑 VIP 客戶：{'是' if is_vip else '否'}\n⏳ 系統自動保留時間：{DEFAULT_DURATION} 分鐘"
    update_google_calendar_event(target_event_id, new_summary, calculated_end_time, new_description)

    log_action(db, "預約", user_name, user_phone, booking_start_time, f"部位:{booking.service_type}, 末5碼:{booking.remittance_last_5}")

    return {"message": "預約成功！", "booking_id": new_booking.id}

@app.delete("/bookings/{booking_id}")
def delete_booking(booking_id: int, db: Session = Depends(get_db)):
    booking_to_delete = db.query(BookingDB).filter(BookingDB.id == booking_id).first()
    if not booking_to_delete: raise HTTPException(status_code=404)

    target_start_time = booking_to_delete.start_time
    target_event_id = booking_to_delete.google_event_id

    log_action(db, "取消", booking_to_delete.user_name, booking_to_delete.user_phone, target_start_time, "客人手動取消預約")

    db.delete(booking_to_delete)
    db.commit()

    if target_event_id:
        revert_google_calendar_event_by_id(target_event_id, target_start_time)
    else:
        revert_google_calendar_event_fallback(target_start_time)

    return {"message": "成功取消預約！"}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
