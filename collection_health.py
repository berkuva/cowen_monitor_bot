"""Reconcile actual source files with retry bookkeeping; never invent success."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import re
from pathlib import Path

from archive_store import Archive, now, release_metadata, write_json
import speaker_policy


def reconcile(root, progress=None):
    root = Path(root)
    path = root / "backfill.json"
    save = progress is None
    if progress is None:
        progress = json.loads(path.read_text()) if path.exists() else {}
    archive = Archive(root)
    policy = speaker_policy.load_policy(root)
    failures = progress.setdefault("failures", {})
    unavailable = progress.setdefault("caption_unavailable", {})
    restricted = progress.setdefault("access_restricted", {})
    resolved = progress.setdefault("resolved_failures", {})
    cleared = 0
    for queue in (failures, unavailable, restricted):
        for video_id, failure in list(queue.items()):
            resolution = None
            record = archive.get(video_id)
            if record and record.get("transcript", {}).get("text", "").strip():
                release_metadata(record["video"])
                resolution = "saved_transcript"
            elif video_id in policy.get("removed", {}):
                resolution = "excluded_by_speaker_policy"
            else:
                held = root / "speaker-review/records" / (video_id + ".json")
                if held.exists() and json.loads(held.read_text()).get("transcript", {}).get("text", "").strip():
                    resolution = "transcript_acquired_speaker_review_pending"
            if resolution:
                resolved[video_id] = {"resolution": resolution, "resolved_at": now(), "previous_failure": failure}
                queue.pop(video_id)
                cleared += 1
            elif queue is failures and failure.get("code") == "no_captions":
                unavailable[video_id] = {**failure,
                    "availability_basis": "caption_provider_report; not a completed transcript",
                    "retry_after": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()}
                queue.pop(video_id)
    held_count = len(list((root / "speaker-review/records").glob("*.json")))
    report = {"checked_at": now(), "retrieval_failures": len(failures),
              "caption_unavailable": len(unavailable), "speaker_review_pending": held_count,
              "access_restricted": len(restricted),
              "resolved_failure_records": len(resolved), "resolved_this_check": cleared,
              "note": "Unavailable captions and held speakers are incomplete, not successful sources."}
    progress["collection_health"] = report
    if save:
        write_json(path, progress)
    return report


def repair_timing(root):
    """Retry one text-only recording per poll, without generating or sending another email."""
    from monitor import get_transcript
    archive = Archive(root)
    path = archive.root / "caption-timing-retries.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    pending = state.setdefault("pending", {})
    today = datetime.now(timezone.utc).date().isoformat()
    if state.get("scan_date") != today:
        # Discover preexisting and newly collected untimed records once per UTC day.
        for file in (archive.root / "records").glob("*.json"):
            record = json.loads(file.read_text())
            if record["transcript"].get("text") and not record["transcript"].get("segments"):
                pending.setdefault(file.stem, {"published": record["video"]["published"]})
        state["scan_date"] = today
        write_json(path, state)
    due = [key for key, info in pending.items() if info.get("retry_after", "") <= now()]
    if not due:
        return
    key = max(due, key=lambda key: pending[key]["published"])
    record = archive.get(key)
    if not record or record["transcript"].get("segments"):
        pending.pop(key)
    else:
        result = get_transcript(record["video"]["url"], with_metadata=True, hosted_only=True)
        def words(text):
            return re.findall(r"\w+", text.casefold())
        prior = record["transcript"]
        if result["segments"] and words(result["text"]) == words(prior["text"]):
            # Preserve the exact text used by the summary, hash and speaker review.
            prior.update(segments=result["segments"], timing_provider=result["provider"],
                         timing_retrieved_at=result["retrieved_at"])
            archive.save(record)
            pending.pop(key)
            print(f"Saved {len(result['segments'])} timed captions for {key}")
        else:
            pending[key]["retry_after"] = (datetime.now(timezone.utc) + timedelta(hours=6)).isoformat()
    write_json(path, state)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True)
    args = parser.parse_args()
    print(json.dumps(reconcile(args.archive), indent=2))
    repair_timing(args.archive)
