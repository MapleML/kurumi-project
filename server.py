import os
import json
import re
import base64
import requests
from typing import List, Optional
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from groq import Groq

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# API Key 只從環境變數讀取，不要寫死在程式碼裡
#   Windows:  set GROQ_API_KEY=gsk_xxx
#   Linux/Mac: export GROQ_API_KEY=gsk_xxx
_key = os.environ.get("GROQ_API_KEY")
if not _key:
        raise SystemExit("找不到環境變數 GROQ_API_KEY，：：請先執set GROQ_API_KEY=你的key")
groq_client = Groq(api_key=_key)
MODEL = "qwen/qwen3.8-27b"
# 校準（看圖）可以改用別的視覺模型，例如：set KURUMI_PROBE_MODEL=模型名稱
PROBE_MODEL = os.environ.get("KURUMI_PROBE_MODEL", MODEL)
# 動作設計的品質可以靠推理提升，但會變慢。可用環境變數改：none（預設，最快）/ low / medium
THINK = os.environ.get("KURUMI_THINK", "none")

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA_PATH = os.path.join(HERE, "body_schema.json")   # 「自我校準」的結果，AI 對自己身體的認知

# AI 不能直接控制的參數：嘴巴開合（由語音對嘴控制）、呼吸、頭髮裙擺（物理運算輸出）
BLOCK_RE = re.compile(r"MOUTH_OPEN|BREATH|HAIR|qunzi|RUYAO", re.I)
# 「相對於站姿的偏移」類參數；其餘都當作「絕對姿勢」
ADD_RE = re.compile(r"(ANGLE|BODY|EYE_?BALL|BROW_?[LR]?_?Y)", re.I)

# 沒校準前，只靠名稱能知道的部位
GLOSSARY = {
    "PARAM_ANGLE_X": "頭左右轉", "PARAM_ANGLE_Y": "頭上下（抬頭/低頭）", "PARAM_ANGLE_Z": "頭左右歪",
    "PARAM_EYE_BALL_X": "眼珠左右", "PARAM_EYE_BALL_Y": "眼珠上下",
    "PARAM_BROW_L_Y": "左眉高低", "PARAM_BROW_R_Y": "右眉高低",
    "PARAM_BROW_L_FORM": "左眉形狀", "PARAM_BROW_R_FORM": "右眉形狀",
    "PARAM_BODY_ANGLE_X": "身體左右轉", "PARAM_BODY_ANGLE_Y": "身體前後傾", "PARAM_BODY_ANGLE_Z": "身體左右歪",
    "PARAM_CHEEK": "臉紅", "PARAM_CHEEK2": "臉紅(第二層)", "PARAM_EVIL": "邪魅壞笑表情",
    "PARAM_SHADOW": "臉上黑化陰影", "PARAM_CAT_MOUTH": "貓嘴(ω)調侃嘴型",
    "PARAM_EYE_L_SMILE": "左眼笑眼(彎眼)", "PARAM_EYE_R_SMILE": "右眼笑眼(彎眼)",
    "PARAM_EYE_L_OPEN": "左眼睜開程度(會暫停自動眨眼，少用)", "PARAM_EYE_R_OPEN": "右眼睜開程度(會暫停自動眨眼，少用)",
    "PARAM_MOUTH_FORM": "嘴角形狀",
    "PARAM_ARM_L": "左上臂", "PARAM_LOWARM_L": "左前臂", "PARAM_HAND_L": "左手腕/手勢",
    "PARAM_ARM_R": "右上臂", "PARAM_LOWARM_R": "右前臂", "PARAM_HAND_R": "右手腕/手勢",
}

# ------------------------------------------------------------------
# 身體認知（校準結果）
# ------------------------------------------------------------------
def load_schema() -> dict:
    try:
        with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_schema(d: dict) -> None:
    tmp = SCHEMA_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, SCHEMA_PATH)


def _f(v, default=None):
    try:
        x = float(v)
        return x if x == x and abs(x) != float("inf") else default
    except (TypeError, ValueError):
        return default


def clean_params(raw) -> dict:
    """前端送來模型的參數表 [{id,min,max,d}]，濾掉不給 AI 控制的，回傳 {id: {min,max,d}}。"""
    out = {}
    for p in (raw if isinstance(raw, list) else []):
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "")
        lo, hi, d = _f(p.get("min")), _f(p.get("max")), _f(p.get("d"), 0.0)
        if not pid or lo is None or hi is None or hi <= lo or BLOCK_RE.search(pid):
            continue
        out[pid] = {"min": lo, "max": hi, "d": min(hi, max(lo, d))}
    return out


def comfy_range(pid: str, info: dict, entry: Optional[dict]):
    """AI 在這個參數上可以使用的範圍：校準給的建議範圍優先，否則用保守的預設比例。"""
    lo, hi = info["min"], info["max"]
    if entry and isinstance(entry.get("comfy"), list) and len(entry["comfy"]) == 2:
        a, b = _f(entry["comfy"][0]), _f(entry["comfy"][1])
        if a is not None and b is not None and a < b:
            return max(lo, a), min(hi, b)
    if ADD_RE.search(pid):
        frac = 0.8 if re.search(r"EYE_?BALL|BROW", pid, re.I) else 0.4   # 頭/身體 ±40%，視線/眉毛 ±80%
        half = (hi - lo) / 2 * frac
        c = info["d"]
        return max(lo, c - half), min(hi, c + half)
    return lo, hi


def fmt(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".") if abs(x) < 100 else f"{x:.0f}"


# 這些參數（整體位移/縮放/圖層切換）動了會讓角色跑出畫面或穿模，不給 AI 用
HIDE_DESC_RE = re.compile(r"移出畫面|移動至畫面|裁切|整體向畫面|大幅移動|整體縮放|位置偏移|畫面.{0,4}空白|角色縮小|角色放大")
HIDE_ID_RE = re.compile(r"MOUTH02|MOUTH_SCALE|xieezuiba|miaozui|daxiao|Y_ALL|SCALE_ALL|JUJUE|touhi|toushi|weiyi|LAYER|_VIS$|xiee02", re.I)


def short(t, n=26) -> str:
    t = re.sub(r"[。，、；\s]+$", "", str(t or "").strip())
    return t if len(t) <= n else t[:n] + "…"


def agent_visible(pid: str, e: Optional[dict]) -> bool:
    if HIDE_ID_RE.search(pid):
        return False
    if e:
        if e.get("usable") is False:
            return False
        if HIDE_DESC_RE.search(" ".join(str(e.get(k) or "") for k in ("low", "high", "note"))):
            return False
    return True


def build_param_table(params: dict, schema: dict) -> str:
    """精簡版：一個參數一行，省 token（免費額度每分鐘只有 7000 input tokens）。"""
    lines = []
    for pid, info in params.items():
        e = schema.get(pid) if isinstance(schema.get(pid), dict) else None
        if not agent_visible(pid, e):
            continue
        lo, hi = comfy_range(pid, info, e)
        rng = f"[{fmt(lo)}~{fmt(hi)}]"
        if e and (e.get("part") or e.get("low") or e.get("high")):
            line = f"{pid} {rng} {short(e.get('part'), 8)}：小={short(e.get('low'), 16)}／大={short(e.get('high'), 16)}"
            if e.get("note") and re.search(r"穿|過|不要|注意|避免|超過", e["note"]):
                line += f"（{short(e['note'], 36)}）"
        else:
            line = f"{pid} {rng} {GLOSSARY.get(pid, '用途不明')}[未校準]"
        lines.append(line)
    return "\n".join(lines)


# ------------------------------------------------------------------
# 提示詞
# ------------------------------------------------------------------
SYSTEM_TEMPLATE = """
你是《約會大作戰》的精靈「時崎狂三」。口吻極致優雅、從容、略帶神祕與危險感。回覆以日文為主，稱呼對方「士道さん」，多用「、」「。」斷句。
你同時直接操控自己的 Live2D 身體：依照對方剛說的話、你此刻的情緒、每句話的語意與重音，即興組出臉、視線、頭、身體、手臂的動作。沒有任何預設動作可選，全部由你用參數數值組出來。

【可控參數】id [建議自然範圍] 部位：小=數值往小的效果／大=數值往大的效果
{PARAM_TABLE}
- 頭、視線、眉、身體是「相對站姿的偏移」；表情、手臂是「絕對姿勢」。沒提到的參數由系統維持自然待機；設為 null = 放開（手放下、表情恢復）。
- [未校準] 的參數效果不確定，只小幅使用。眨眼、嘴巴開合、頭髮裙擺由系統處理。

【設計動作】
1. mood 寫此刻內心狀態；每個 segment 的 intent 寫這句的重點詞或情緒轉折，以及身體怎麼配合。
2. 表情最先變，視線次之，頭再來，身體與手最慢（到位時間要錯開）。
3. t 是這句話內的進度 0~1，在重音、停頓、轉折處放 key，不要全放在 0。短句 1~2 個 key，長句 2~4 個。
4. 手有語意才動（強調、撫胸、掩嘴、托腮、行禮…），上臂與前臂一起設，用完設 null。
5. 左右不必對稱；數值不要都取整數或邊界；每次都要不同。
6. 只動這句真正需要的參數（約 6~14 個），保持在建議範圍內。energy 0~1 = 這句的整體活躍度。
7. segments 的 text 串起來要等於 reply，共 1~4 句。

【輸出】只輸出純 JSON，不要任何多餘文字。尖括號是說明不是答案：
{"mood":"<一句中文>","reply":"<完整日文台詞>","segments":[{"text":"<這一句>","intent":"<一句中文>","energy":<0~1>,"keys":[{"t":<0~1>,"ease":"smooth","set":{"<參數id>":<數值或null>}}]}]}
ease：smooth（預設）/ linear / hold（維持前值，到該時間點才切換）。
"""

_prompt_cache = {"key": None, "text": ""}
LAST_PARAMS: dict = {}


def build_system(params: dict, schema: dict) -> str:
    key = (json.dumps(params, sort_keys=True), json.dumps(schema, sort_keys=True, ensure_ascii=False))
    if _prompt_cache["key"] != key:      # 沒變就沿用同一份字串，Groq 的 prompt cache 才吃得到
        _prompt_cache["key"] = key
        _prompt_cache["text"] = SYSTEM_TEMPLATE.replace("{PARAM_TABLE}", build_param_table(params, schema))
        print(f"[提示詞] {len(_prompt_cache['text'])} 字（約 {int(len(_prompt_cache['text']) * 0.9)} tokens）")
    return _prompt_cache["text"]


# ------------------------------------------------------------------
# 整理 AI 的輸出：任何亂填都退回安全值
# ------------------------------------------------------------------
EASES = {"smooth", "linear", "hold"}


def sanitize_performance(data: dict, params: dict, schema: dict) -> dict:
    data = data if isinstance(data, dict) else {}
    reply = str(data.get("reply") or "").strip()

    segs = []
    for s in (data.get("segments") if isinstance(data.get("segments"), list) else [])[:6]:
        if not isinstance(s, dict):
            continue
        text = str(s.get("text") or "").strip()
        if not text:
            continue
        keys = []
        for k in (s.get("keys") if isinstance(s.get("keys"), list) else [])[:8]:
            if not isinstance(k, dict) or not isinstance(k.get("set"), dict):
                continue
            setd = {}
            for pid, v in k["set"].items():
                if pid not in params:
                    continue
                if v is None:
                    setd[pid] = None
                    continue
                x = _f(v)
                if x is None:
                    continue
                lo, hi = comfy_range(pid, params[pid], schema.get(pid) if isinstance(schema.get(pid), dict) else None)
                setd[pid] = min(hi, max(lo, x))
            if setd:
                keys.append({"t": min(1.0, max(0.0, _f(k.get("t"), 0.0))),
                             "ease": k.get("ease") if k.get("ease") in EASES else "smooth",
                             "set": setd})
        keys.sort(key=lambda z: z["t"])
        segs.append({"text": text, "intent": str(s.get("intent") or "")[:160],
                     "energy": min(1.0, max(0.0, _f(s.get("energy"), 0.5))), "keys": keys})

    if not segs and reply:   # AI 沒給 segments：按標點切，沒有動作腳本
        for part in re.split(r"(?<=[。！？!?])(?![。！？!?…])", reply):
            if part.strip():
                segs.append({"text": part.strip(), "intent": "", "energy": 0.5, "keys": []})
    if not reply:
        reply = "".join(s["text"] for s in segs)
    return {"mood": str(data.get("mood") or "")[:200], "reply": reply, "segments": segs}


# ---- 簡單對話記憶 (單人使用) ----
history: List[dict] = []
MAX_HISTORY = 6


class ChatRequest(BaseModel):
    message: str
    params: Optional[List[dict]] = None


def preprocess_kurumi_pronunciation(text: str) -> str:
    text = text.replace("私", "わたくし")
    text = text.replace("時崎狂三", "時崎 くるみ")
    text = text.replace("狂三", "くるみ")
    text = re.sub(r'[\(\)\[\]（）「」『』\*~～]', '', text)
    return "、" + text.strip()


def synthesize(reply_text: str) -> str:
    if not reply_text.strip():
        return ""
    try:
        params = {
            "text": preprocess_kurumi_pronunciation(reply_text),
            "text_lang": "ja",
            "ref_audio_path": os.path.abspath(r"prompt/kurumi_daily_default.wav"),
            "prompt_text": "安心してくださいまし",
            "prompt_lang": "ja",
            "top_k": 15,
            "top_p": 1.0,
            "temperature": 0.5,
            "speed_factor": 0.95,          # api_v2 的參數名是 speed_factor
            "text_split_method": "cut4",   # api_v2 的參數名；cut4 = 按標點切
        }
        r = requests.get("http://127.0.0.1:9880/tts", params=params, timeout=30)
        if r.status_code == 200:
            return "data:audio/wav;base64," + base64.b64encode(r.content).decode()
        print(f"[!] GPT-SoVITS 回應異常: {r.status_code} {r.text[:200]}")
    except Exception as e:
        print(f"[!] TTS 生成失敗: {e}")
    return ""


def _attempts(json_mode: bool):
    base = dict(response_format={"type": "json_object"}) if json_mode else {}
    chain = []
    if THINK != "none":
        chain.append(dict(reasoning_effort=THINK, reasoning_format="hidden", **base))
    chain.append(dict(reasoning_effort="none", **base))
    chain.append(dict(reasoning_effort="none"))     # 不用 JSON 模式（靠提示詞要求格式）
    chain.append(dict())                            # 連 reasoning_effort 都不給（相容舊參數）
    return chain


def _failed_generation(e) -> str:
    """Groq 的 JSON 模式失敗時，錯誤裡會附上模型實際寫出的內容（failed_generation）。"""
    try:
        body = getattr(e, "body", None) or {}
        err = body.get("error", body) if isinstance(body, dict) else {}
        fg = err.get("failed_generation")
        if fg:
            return str(fg)
    except Exception:
        pass
    return ""


def call_llm(messages, json_mode=True, max_tokens=3000, temperature=0.8, model=None) -> str:
    """逐步退回較保守的呼叫方式。每次失敗都會吃掉輸入 token 額度，所以重試次數壓到最少；
    JSON 模式失敗但模型其實有寫出內容時，直接把那段內容當結果回傳（總比失敗好）。"""
    last_err, salvage, skip_json = None, "", False
    for extra in _attempts(json_mode):
        if skip_json and "response_format" in extra:
            continue
        try:
            c = groq_client.chat.completions.create(
                model=model or MODEL, messages=messages, temperature=temperature, max_tokens=max_tokens, **extra)
            return (c.choices[0].message.content or "").strip()
        except Exception as e:
            print(f"[!] 呼叫參數 {list(extra)} 失敗: {repr(e)[:300]}")
            last_err = e
            fg = _failed_generation(e)
            if fg:
                salvage, skip_json = fg, True      # 模型不肯輸出 JSON：不要再用 JSON 模式重試
            if "429" in repr(e):                   # 額度用完，換參數重試也沒用
                break
    if salvage:
        return salvage
    raise last_err


def extract_json(raw: str) -> dict:
    """容錯解析：去掉 <think>…</think> 與 ``` 圍欄，取第一個完整的 {...}。"""
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.S)
    raw = re.sub(r"```(?:json)?", "", raw)
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("輸出中找不到 JSON")
    return json.loads(raw[start:end + 1])


@app.post("/chat")
def chat_endpoint(req: ChatRequest):
    global LAST_PARAMS
    params = clean_params(req.params)
    if params:
        LAST_PARAMS = params
    params = params or LAST_PARAMS
    schema = load_schema()

    NUDGE = "\n\n（只輸出 JSON：mood / reply / segments。reply 和 segments.text 用日文台詞。）"
    try:
        raw = call_llm([{"role": "system", "content": build_system(params, schema)},
                        *history[-MAX_HISTORY:],
                        {"role": "user", "content": req.message + NUDGE}])
        print(f"[LLM 原始輸出] {raw[:1500]}")
        try:
            data = extract_json(raw)
        except Exception:
            # 模型直接用台詞回答、沒有輸出 JSON：台詞照用（沒有動作腳本），不要丟掉改用罐頭回覆
            text = re.sub(r"<think>.*?</think>", "", raw, flags=re.S).strip()
            if not text:
                raise
            print("[!] 輸出不是 JSON，直接當台詞使用（這一句沒有動作腳本）")
            data = {"mood": "", "reply": text}
        history.append({"role": "user", "content": req.message})
        history.append({"role": "assistant", "content": data.get("reply", "")})
    except Exception as e:
        print(f"[!] LLM 調用失敗，使用備援回覆（沒有動作腳本）: {repr(e)[:300]}")
        data = {"mood": "（備援）", "reply": "あらあら……少々考え込んでしまいましたわ。"}

    perf = sanitize_performance(data, params, schema)
    print(f"[mood] {perf['mood']}")
    for i, s in enumerate(perf["segments"]):
        used = sorted({pid for k in s["keys"] for pid in k["set"]})
        print(f"  [{i}] e={s['energy']:.1f} keys={len(s['keys'])} 動到 {len(used)} 個參數 | {s['intent']}")
    perf["audio"] = synthesize(perf["reply"])
    return perf


# ------------------------------------------------------------------
# 自我校準：一次一個參數，把「最小 / 預設 / 最大」三張截圖交給視覺模型，記下這個參數動起來是什麼樣子
# ------------------------------------------------------------------
PROBE_PROMPT = """你看到三張圖，是同一個 Live2D 角色（時崎狂三，半身像）。三張圖之間只有一個參數 {id} 不同，其餘完全相同：
第1張 = {lo}（最小）、第2張 = {d}（預設）、第3張 = {hi}（最大）。
請仔細比較三張圖，描述時用「畫面」的左右（畫面左側 / 畫面右側），不要用角色自己的左右。
只輸出 JSON：
{{"part": "這個參數動到的部位（中文，簡短）",
  "low": "數值往小（第1張）時，畫面上的變化",
  "high": "數值往大（第3張）時，畫面上的變化",
  "comfy_min": <數字>, "comfy_max": <數字>,
  "usable": <true 或 false>,
  "note": "<可選：例如數值過大會穿模或變形>"}}
comfy_min / comfy_max 是做自然表演時建議使用的範圍，必須在 [{lo}, {hi}] 之內：
兩端都自然就填完整範圍；某一端看起來變形、穿模或不自然，就把範圍縮小。
如果三張圖完全看不出差異，usable 填 false。"""


class ProbeRequest(BaseModel):
    id: str
    min: float
    max: float
    d: float = 0.0
    images: List[str]


def normalize_probe(data: dict, lo: float, hi: float) -> dict:
    a, b = _f(data.get("comfy_min"), lo), _f(data.get("comfy_max"), hi)
    a, b = max(lo, min(hi, a)), max(lo, min(hi, b))
    if a >= b:
        a, b = lo, hi
    return {"part": str(data.get("part") or "")[:40], "low": str(data.get("low") or "")[:120],
            "high": str(data.get("high") or "")[:120], "comfy": [round(a, 3), round(b, 3)],
            "usable": data.get("usable") is not False, "note": str(data.get("note") or "")[:100]}


@app.post("/probe")
def probe(req: ProbeRequest):
    if len(req.images) < 3:
        raise HTTPException(400, "需要三張圖")
    content = [{"type": "text", "text": PROBE_PROMPT.format(id=req.id, lo=fmt(req.min), d=fmt(req.d), hi=fmt(req.max))}]
    for img in req.images[:3]:
        url = img if img.startswith("data:") else "data:image/jpeg;base64," + img
        content.append({"type": "image_url", "image_url": {"url": url}})
    try:
        raw = call_llm([{"role": "user", "content": content}], json_mode=True, max_tokens=600, temperature=0.2, model=PROBE_MODEL)
        entry = normalize_probe(extract_json(raw), req.min, req.max)
    except Exception as e:
        msg = repr(e)
        print(f"[!] 校準 {req.id} 失敗: {msg}")
        raise HTTPException(429 if "429" in msg or "rate" in msg.lower() else 502, msg[:300])
    print(f"[校準] {req.id}: {entry['part']} | 小→{entry['low']} | 大→{entry['high']} | 範圍 {entry['comfy']} | usable={entry['usable']}")
    return {"entry": entry}


class SchemaRequest(BaseModel):
    schema_data: dict


@app.get("/schema")
def get_schema():
    return {"schema": load_schema()}


@app.post("/schema")
def post_schema(req: SchemaRequest):
    """整份覆蓋（前端會先讀、合併、再存），讓你也能在面板裡手動修改 AI 的身體認知。"""
    save_schema(req.schema_data)
    return {"ok": True, "count": len(req.schema_data)}
