#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把站点上的本地话题/词汇过一遍免费 AI（GitHub Models），生成 topics_ai.json。
站点前端会自动读取并合并：{v, ts, map:{标题:{mean,from,tone,scene,ex}}}

用法：
  python3 scripts/enrich_topics.py            # 增量（默认 30 天内不重复跑）
  python3 scripts/enrich_topics.py --force    # 强制全量重跑
"""
import json
import os
import re
import sys
import time
import urllib.request

SITE = os.environ.get("SITE_BASE", "https://beforeglow-2412.surge.sh")
OUT = "topics_ai.json"
AI_URL = os.environ.get("LLM_BASE_URL") or "https://models.github.ai/inference/chat/completions"
AI_MODEL = os.environ.get("LLM_MODEL") or "openai/gpt-4o-mini"
_KIND = "openai"
# 候选端点/模型（第一个探测成功的会被采用）
_BASE = (os.environ.get("LLM_BASE_URL") or "").strip()
CANDIDATES = []
if _BASE:
    CANDIDATES.append((_BASE, AI_MODEL))
CANDIDATES.append(("https://models.github.ai/inference/chat/completions", AI_MODEL))
# 无 key 的免费兜底（OpenAI 兼容）
CANDIDATES.append(("ddg", "gpt-4o-mini"))
TOKEN = (os.environ.get("LLM_API_KEY") or "").strip() or os.environ.get("GITHUB_TOKEN")
BATCH = 5
DEADLINE = 45 * 60  # 全流程最多跑 9 分钟，超时就写已有的
MAX_AGE = 30 * 24 * 3600
# 单次最多补多少条（防止一次爆掉一整天的 token）；可用环境变量覆盖
MAX_PER_RUN = int(os.environ.get("MAX_PER_RUN", "60"))

SYS = (
    "你是中文直播编导，服务对象是抖音娱乐主播。给你一批条目标题（话题/词汇/热梗），"
    "给每一条写直播里能直接用的小卡片。全部说人话，不要教程腔，不要「作为一个AI」这类废话。\n"
    "写的时候记住：主播是照着念的，句子要能直接开口；要具体到这一条梗本身，"
    "不要用「可以用来互动」「适合活跃气氛」这种放到哪条都成立的废话。\n"
    "字段：\n"
    "【按「类型」分档，别一律写满】\n"
    "· 类型＝热梗 → 下面所有字段都写足（这类是要学会用的，越细越好）。\n"
    "· 类型＝热榜 / 话题 / 词汇 → 只写两样（词汇多半和热梗重复，重复时页面会用热梗那条，不值得单独细写）：\n"
    "    mean=两句话。第一句说清「是什么」（发生了什么 / 在聊什么），"
    "第二句说「为什么值得聊」（为什么上榜 / 为什么观众想接）。都具体，别复述标题。\n"
    "    ex=怎么用。只写一行，格式「你：<一句能直接念出口的话>」。"
    "只有完全确定这条该怎么开口时才写；只要有一点拿不准、或需要编背景才说得通，"
    "就留空字符串 —— 宁可没有，也不要编错。\n"
    "    其余字段（from/tone/scene/avoid/seg）一律留空。\n"
    "\n"
    "mean=是什么（热梗/词汇：30-60字，说清什么意思、现在大家怎么用；热榜/话题：按上面两句话写。都要具体，别复述标题）\n"
    "from=出处（怎么来的：哪部剧/哪个视频/哪个平台/大概什么时候。已给「已知出处」就沿用并说清楚；"
    "真的查不到就写「没有单一可考的最初出处」，绝对不要编造剧名、人名、年份）\n"
    "tone=调性（2-6字，如「自嘲」「温和治愈」「轻松吐槽」）\n"
    "scene=场景（直播里什么时候用，列2-3个，用「、」隔开）\n"
    "avoid=避雷（这条梗什么时候不能用、硬用会怎样。20-40字，必须具体到这条梗）\n"
    "ex=使用示范（3条对话，覆盖不同场景：接弹幕 / 连麦夸人 / PK或自嘲。"
    "每条先「观众：…」换行再「你：…」，句子要短，像真的在说话）\n"
    "seg=详细版（**仅热梗/词汇需要**，给下播后学，要比 mean 和 ex 展开得多）：输出一个对象 "
    "{what,from,tone,scene,avoid,ops}。其中 ops 是**三种不同说法 + 翻车怎么救**，"
    "格式严格如下（用\n换行）：\n"
    "1. 温柔版：<一句能直接念的话>\n"
    "2. 整活版：<更用力、更好笑的说法>\n"
    "3. 反矫情版：<自嘲或拆台的说法>\n"
    "冷场怎么救：<观众没反应时接什么>\n"
    "有人杠怎么接：<被抬杠/开黄腔时怎么不翻脸地接住>\n"
    "别说的时候：<什么场景绝对不能用，一句话>\n"
    "what/from/tone/scene/avoid 比简述版各多 20-40 字，要更具体。\n"
    "stale=时效判断：这条今天已经没人用了（特效失效、节日已过、事件结束超一个月）写 1，否则写 0；拿不准写 0\n"
    "fresh=大概什么时候开始流行，格式 2025-09，不确定留空\n"
    "如果某条是热榜新闻（标题像事件/新闻，不是梗），不要硬套梗的写法：\n"
    "mean 写这条讲了什么（一句大白话，让人看懂）；\n"
    "from 写来源，比如「今天 微博热搜 第 7 位」「抖音热榜」；\n"
    "tone 写氛围词，比如「吃瓜」「祝福向」「争议中」；\n"
    "scene 写什么时候能聊（开播暖场、中场闲聊）；\n"
    "avoid 写风险：别站队、别评价当事人私事、别传播未经证实的信息；\n"
    "ex 仍然给 3 条，重点是主播怎么开口接这条新闻（可以不作评价，只说看到什么）。\n"
    "严格输出 JSON 数组，每项 {t,mean,from,tone,scene,avoid,ex,seg,stale,fresh}，t 必须和输入标题一字不差。"
    "不要 markdown、不要代码块、不要多余解释。"
)



import signal


class _HardTimeout(Exception):
    pass


def _alarm(signum, frame):
    raise _HardTimeout("request timed out")


def _with_timeout(fn, secs):
    """Linux 上用 SIGALRM 硬砍，避免请求挂住不出声。"""
    try:
        old = signal.signal(signal.SIGALRM, _alarm)
        signal.setitimer(signal.ITIMER_REAL, secs)
        try:
            return fn()
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old)
    except AttributeError:
        return fn()


def _ddg_chat(sys_prompt, user_msg, timeout=60):
    """DuckDuckGo AI Chat（免 key）：先拿 vqd，再走 SSE 流。"""
    ua = {"User-Agent": "Mozilla/5.0", "x-vqd-accept": "1"}
    req = urllib.request.Request("https://duckduckgo.com/duckchat/v1/status", headers=ua)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        vqd = r.headers.get("x-vqd-4") or ""
    if not vqd:
        raise RuntimeError("no vqd")
    body = {
        "model": "gpt-4o-mini",
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_msg},
        ],
    }
    req = urllib.request.Request(
        "https://duckduckgo.com/duckchat/v1/chat",
        data=json.dumps(body).encode(),
        headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json", "x-vqd-4": vqd},
    )
    out = []
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for raw in r:
            line = raw.decode("utf-8", "ignore").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                d = json.loads(payload)
            except Exception:
                continue
            if d.get("message"):
                out.append(d["message"])
    return "".join(out)

def http_json(url, timeout=40):
    req = urllib.request.Request(url, headers={"User-Agent": "beforeglow-bot"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))



def is_good(d):
    """已有内容是否够用。

    2026-12-10 调整：原标准「释义>=25字 且 必须有避雷」过严——
    已补的 130 条几乎都是 18~22 字、无避雷，于是每天被 --force 全量重跑，
    补完仍不合格，第二天再跑一遍。一个月白烧约 8 元，内容却一个字没变好。
    现在：释义 >=18 字即可用；避雷改成"有就更好，没有不算不合格"。
    """
    if not isinstance(d, dict):
        return False
    mean = str(d.get("mean") or "").strip()
    if len(mean) < 18:
        return False
    return True


def load_pool():
    """从站点取本地话题与词汇，拼成待处理清单。"""
    items, seen = [], set()
    for name, url in (("topics.json", SITE + "/topics.json"), ("vocab.json", SITE + "/vocab.json")):
        try:
            d = http_json(url + "?e=" + str(int(time.time())))
            lst = d.get("list") if isinstance(d, dict) else d
            print("fetch", name, len(lst or []))
        except Exception as e:
            print("fetch fail", name, repr(e))
            continue
        for row in lst or []:
            if not isinstance(row, list) or len(row) < 2:
                continue
            t = str(row[1]).strip()
            if not t or t in seen:
                continue
            seen.add(t)
            items.append({
                "t": t,
                "k": str(row[0] or ""),
                "o": str(row[2] or ""),
                "r": str(row[3] or ""),
            })
    # 热榜（结构不同：{list:[{p,t,h}]}）
    try:
        d = http_json(SITE + "/hot_topics.json?e=" + str(int(time.time())))
        rows = d.get("list") or []
        n = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            t = str(row.get("t") or "").strip()
            if not t or t in seen or len(t) > 42:
                continue
            seen.add(t)
            items.append({"t": t, "k": "热榜", "o": str(row.get("p") or ""), "r": ""})
            n += 1
        print("fetch hot_topics", n)
    except Exception as e:
        print("fetch fail hot_topics", repr(e))

    return items


# ── 简化档：热榜 / 话题 / 词汇 只写两句 + 一句用法（2026-12-12）──
# 光在 SYS 里"劝"模型少写没用（实测仍按全套输出，单批 124 秒、顶满 2200 token）。
# 改成按类型分批 + 两套提示词，从结构上逼它少写。
SYS_LITE = (
    "你是中文直播编导。给你一批「热榜新闻标题 / 聊天话题 / 直播口头语」。\n"
    "每条只写两样，不要多写：\n"
    "mean＝两句话。第一句说清「是什么」（发生了什么 / 在聊什么），"
    "第二句说「为什么值得聊」（为什么上榜 / 为什么观众想接）。\n"
    "ex＝「你：<一句能直接念出口的话>」。只有完全确定怎么开口时才写；"
    "拿不准、或要编背景才说得通，就留空字符串。\n"
    "只输出纯 JSON 数组，每条形如 {\"t\":\"原词\",\"mean\":\"...\",\"ex\":\"...\"}。\n"
    "绝对不要输出 from / tone / scene / avoid / seg / detail 这些字段。\n"
)

def ai_batch(chunk, old_map, timeout=60, kind="openai", sys_prompt=None):
    """chunk: [{t,k,o,r}] -> {t:{mean,from,tone,scene,ex}}"""
    payload = []
    for x in chunk:
        row = {"t": x["t"], "类型": x["k"], "开口": x["o"], "接话": x["r"]}
        prev = old_map.get(x["t"]) or {}
        if prev.get("from"):
            row["已知出处"] = prev["from"]
        if prev.get("mean"):
            row["已知含义"] = prev["mean"]
        payload.append(row)
    body = {
        "model": AI_MODEL,
        "messages": [
            {"role": "system", "content": sys_prompt or SYS},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        "temperature": 0.6,
        "max_tokens": 2200,
    }
    if kind == "ddg":
        content = _with_timeout(lambda: _ddg_chat(SYS, json.dumps(payload, ensure_ascii=False), timeout), timeout + 5)
        return _collect(_salvage(content))
    req = urllib.request.Request(
        AI_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "ignore")
        _ct = r.headers.get("content-type", "")
    try:
        d = json.loads(raw)
    except Exception:
        print("RAW[%s][%s] %s" % (r.status, _ct, raw[:200].replace(chr(10), " ")))
        raise
    content = d["choices"][0]["message"]["content"]
    content = re.sub(r"^```(?:json)?|```$", "", content.strip(), flags=re.M).strip()
    return _collect(_salvage(content))



def _salvage(text):
    """模型偶尔会带前言、截断或加代码块，尽量把对象捞出来。"""
    t = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.M).strip()
    try:
        v = json.loads(t)
        if isinstance(v, dict):
            return v.get("items") or v.get("list") or [v]
        return v if isinstance(v, list) else []
    except Exception:
        pass
    m = re.search(r"\[.*\]", t, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:
            pass
    out = []
    for obj in re.findall(r"\{[^{}]*\}", t):
        try:
            out.append(json.loads(obj))
        except Exception:
            continue
    return out

def _collect(arr):
    out = {}
    for it in arr:
        t = str(it.get("t") or "").strip()
        if not t:
            continue
        rec = {}
        for k in ("mean", "from", "tone", "scene", "ex", "fresh"):
            v = it.get(k)
            if isinstance(v, str) and v.strip():
                v = re.sub(r"^(含义|出处|调性|场景|使用示范|是什么)[：:]\s*", "", v.strip())
                rec[k] = v
        if str(it.get("stale")).strip() in ("1", "True", "true"):
            rec["stale"] = 1
        if rec:
            key = re.sub(r"[「」『』]", "", t)
            out[key or t] = rec
    return out


def main():
    force = "--force" in sys.argv
    old = {}
    if os.path.exists(OUT):
        try:
            old = json.load(open(OUT, encoding="utf-8"))
        except Exception:
            old = {}
    old_map = old.get("map") or {}
    age = int(time.time()) - int(old.get("ts") or 0)
    if not force and old_map and age < MAX_AGE:
        print("skip: topics_ai.json 还新（%.1f 天前），要重跑加 --force" % (age / 86400.0))
        return

    if not TOKEN:
        print("no token, abort")
        sys.exit(1)

    global AI_URL, AI_MODEL
    picked = None
    for url, model in CANDIDATES:
        try:
            AI_URL, AI_MODEL = url, model
            _kind = "ddg" if url == "ddg" else "openai"
            got = ai_batch([{"t": "测试", "k": "词汇", "o": "你好", "r": "你好呀"}], {}, timeout=45, kind=_kind)
            if got:
                picked = (url, model)
                globals()["_KIND"] = _kind
                print("AI ok:", url, model)
                break
        except Exception as e:
            print("AI probe fail:", url, model, repr(e)[:200])
    if not picked:
        print("::warning title=AI 不可用::所有候选端点都失败，本次跳过 AI 补全（站点仍用手写内容）")
        return

    items = load_pool()
    print("total titles:", len(items))
    if not items:
        print("nothing to do")
        return

    before = len(items)
    if force:
        items = [x for x in items if not is_good(old_map.get(x["t"]))]
        print("upgrade needed:", len(items), "of", before)
    elif old_map:
        items = [x for x in items if x["t"] not in old_map]
        print("skip done:", before - len(items), "remain:", len(items))

    if len(items) > MAX_PER_RUN:
        print("cap this run: %d -> %d (rest left for next run)" % (len(items), MAX_PER_RUN))
        items = items[:MAX_PER_RUN]

    done, fail = 0, 0
    t0 = time.time()
    _bs = 4 if _KIND == "ddg" else BATCH
    # 2026-12-12：按类型分组——热梗先用全套写（质量优先），其余只写两句。
    _hot = [x for x in items if str(x.get("k") or "") == "热梗"]
    _rest = [x for x in items if str(x.get("k") or "") != "热梗"]
    items = _hot + _rest
    print("split: 热梗 %d 条（全套） / 其他 %d 条（两句）" % (len(_hot), len(_rest)))
    for i in range(0, len(items), _bs):
        chunk = items[i:i + _bs]
        if time.time() - t0 > DEADLINE:
            print("deadline reached, keep what we have")
            break
        for attempt in range(2):
            try:
                _is_hot = all(str(x.get("k") or "") == "热梗" for x in chunk)
                got = ai_batch(chunk, old_map, timeout=150, kind=_KIND,
                               sys_prompt=(SYS if _is_hot else SYS_LITE))
                for t, rec in got.items():
                    old_map[t] = rec
                done += len(got)
                print("batch %d-%d ok %d" % (i, i + len(chunk) - 1, len(got)))
                break
            except Exception as e:
                print("batch %d retry %d %r" % (i, attempt + 1, e))
                time.sleep(2)
        else:
            fail += len(chunk)
        time.sleep(1.5)

    if not old_map:
        print("::error title=AI 全失败::一条都没生成，先不写文件")
        sys.exit(1)
    out = {"v": 1, "ts": int(time.time()), "n": len(old_map), "map": old_map}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print("wrote %s  map=%d  ok=%d fail=%d" % (OUT, len(old_map), done, fail))


if __name__ == "__main__":
    main()
