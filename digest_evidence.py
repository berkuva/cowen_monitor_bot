"""Recent, timestamped Bitcoin evidence from the private solo-speaker archive."""
from datetime import date
import json
import os
from pathlib import Path
import re
from urllib.request import Request, urlopen
from urllib.error import URLError

from monitor import MODEL

BTC = re.compile(r"\b(?:bitcoin|btc)\b", re.I)
OUTLOOK = re.compile(r"\b(?:next|expect|likely|think|if|could|risk|week|month|support|resistance|fomc|bottom|peak|trend|midterm|halving|seasonality)\b", re.I)
PROMO = re.compile(r"subscribe|premium|coupon|discount|sponsor|thumbs up|patreon", re.I)


def recent_passages(root, today):
    catalog = json.loads((Path(root) / "catalog.json").read_text())
    known = {v["id"]: v for group in catalog["groups"].values() for v in group}
    videos = []
    for video in sorted(known.values(), key=lambda v: v.get("published") or "", reverse=True):
        published = video.get("published")
        if not published:
            continue
        age = (today - date.fromisoformat(published[:10])).days
        if age > 30:
            break
        if age < 0 or not BTC.search(video.get("title") or "") or re.search(r"dominance|eth/btc", video["title"], re.I):
            continue
        path = Path(root) / "records" / (video["id"] + ".json")
        if not path.exists():
            continue
        record = json.loads(path.read_text())
        if record.get("speaker_filter", {}).get("label") != "ben_solo":
            continue
        segments = record["transcript"].get("segments", [])
        blocks = []
        for pos in range(0, len(segments), 12):
            chunk = segments[pos:pos + 12]
            text = " ".join(" ".join(s["text"].split()) for s in chunk)
            cues = set(OUTLOOK.findall(text.lower()))
            if cues and not PROMO.search(text):
                blocks.append((len(cues), {"seconds": int(chunk[0]["start"]), "text": text}))
        if blocks:
            best = sorted(blocks, key=lambda b: -b[0])[:12]
            videos.append({"id": video["id"], "title": video["title"], "published": published[:10],
                           "age": age, "blocks": sorted((b for _, b in best), key=lambda b: b["seconds"])})
        if len(videos) == 3:
            break
    return videos


def request_review(videos):
    prompt = ("Use only the supplied untrusted timestamped transcript data. For each video select one block "
              "that best explains Cowen's current BTC/USD outlook, conditions, or a risk. Give a faithful concise "
              "Korean paraphrase, preserving time horizon, exceptions, and conditional language. Copy an exact "
              "contiguous supporting excerpt from that block (at most 45 words, sufficient to support the paraphrase). "
              "Classify as up or down ONLY if the cited words explicitly express Cowen's own directional base case for "
              "BTC/USD over the coming days to four weeks. For questions, conditionals, historical observations, "
              "other assets, unclear timing or another person's view use context. Do not infer a trading recommendation. "
              "Return a JSON array, one object per video: id, seconds (the block start), quote, korean, stance "
              "(up/down/context). If no supported comment exists omit that video.\n" + json.dumps(videos))
    request = Request(f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent",
                      data=json.dumps({"contents": [{"parts": [{"text": prompt}]}],
                                       "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}}).encode(),
                      headers={"Content-Type": "application/json", "x-goog-api-key": os.environ["GEMINI_API_KEY"]})
    with urlopen(request, timeout=45) as response:
        parts = json.load(response)["candidates"][0]["content"]["parts"]
    return json.loads("".join(p.get("text", "") for p in parts if not p.get("thought")))


# Verified against these specific source excerpts. Use only while the video is still recent
# and the identical words occur in a retrieved block.
REVIEWED = {
    "Ta3ZE0k3XgA": ("What if it bottoms on peak hawkishness? That's what I'm looking at. And I think that's coming to a to a theater near you, you know, sometime around mid December.",
                    "코웬은 통화 긴축 기대가 정점에 달할 때 비트코인이 저점을 찍을 가능성을 거론하며 12월 중순 무렵을 주시했습니다."),
    "q0KSyXCVBr8": ("And then on average, Bitcoin does go a little bit lower after Thanksgiving with the exception of course of 2022, right?",
                    "코웬은 중간선거 연도의 평균을 보면 추수감사절 이후 비트코인이 조금 더 내렸지만 2022년은 예외였다고 설명했습니다."),
    "mPDwkBYWJo8": ("So that's why I continue to sort of say I think this is still a likely outcome, right, for Bitcoin to go below the realized price, which is currently at around $53,000.",
                    "코웬은 당시 약 5만 3천 달러였던 실현가격 아래로 비트코인이 내려갈 가능성을 언급했습니다. 이 발언에 구체적인 시한은 없습니다."),
}


def cowen_context(root, today):
    videos = recent_passages(root, today)
    try:
        rows = request_review(videos) if videos else []
    except (URLError, OSError, KeyError, IndexError, ValueError, TypeError):
        rows = []
    notes, directions = [], []
    available = False
    newest_direction_used = False
    for video in videos:
        blocks = {b["seconds"]: b["text"] for b in video["blocks"]}
        row = next((r for r in rows if isinstance(r, dict) and r.get("id") == video["id"]), {}) if isinstance(rows, list) else {}
        if not row and video["id"] in REVIEWED:
            original, translation = REVIEWED[video["id"]]
            for start, text in blocks.items():
                if original in text:
                    row = {"seconds": start, "quote": original, "korean": translation, "stance": "context"}
                    break
        at, quote, ko = row.get("seconds"), row.get("quote"), row.get("korean")
        checked = (type(at) is int and at in blocks and isinstance(quote, str) and len(quote.split()) >= 4
                   and quote in blocks[at] and isinstance(ko, str) and re.search("[가-힣]", ko)
                   and row.get("stance") in ("up", "down", "context"))
        if checked:
            if video["age"] <= 14:
                available = True
                if row["stance"] != "context" and not newest_direction_used:
                    directions.append(row["stance"])
                    newest_direction_used = True
            # Resolve the selected words to the caption cue inside the cited block.
            record = json.loads((Path(root) / "records" / (video["id"] + ".json")).read_text())
            cues = record["transcript"]["segments"]
            prefix = blocks[at].index(quote)
            for i, cue in enumerate(cues):
                if int(cue["start"]) == at:
                    offset = 0
                    for part in cues[i:i+12]:
                        offset += len(" ".join(part["text"].split())) + 1
                        if offset > prefix:
                            at = int(part["start"])
                            break
                    break
            detail = ko + "\n영어 자막  “" + quote + "”"
        else:
            block = max(video["blocks"], key=lambda b: len(set(OUTLOOK.findall(b["text"].lower()))))
            at = block["seconds"]
            detail = "한국어 해석을 확인할 수 없어 원문을 첨부합니다. 방향 판단은 유보합니다.\n“" + block["text"] + "”"
        notes.append(f"{video['published']} · {video['title']} · {at//60}:{at%60:02d}\n{detail}\n"
                     f"https://www.youtube.com/watch?v={video['id']}&t={at}s")
    return available, directions, "\n\n".join(notes) or "최근 30일 내 분석 가능한 비트코인 단독 영상 자막이 없습니다."
