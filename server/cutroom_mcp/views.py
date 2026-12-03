"""Compact views of server data for Claude: only what editing decisions need.

Pure functions over the server's JSON, so they are testable without a server.
Times are rounded to hundredths of a second; defaults (full-frame crop, no fades)
are left out.
"""

from __future__ import annotations

import json
from typing import Any

FULL_FRAME = {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}


def dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False)


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 2)


def _drop_none(d: dict) -> dict:
    return {k: v for k, v in d.items() if v is not None}


def media_names(media: list[dict]) -> dict[str, str]:
    return {m["id"]: m["name"] for m in media}


def display_size(item: dict) -> tuple[int, int] | None:
    """A video's width and height as shown, after rotation."""
    info = item.get("info") or {}
    w, h = info.get("width"), info.get("height")
    if not w or not h:
        return None
    return (h, w) if info.get("rotation", 0) % 180 else (w, h)


def media_row(item: dict, overview: dict | None = None) -> dict:
    """One bin item: what it is, whether it is ready, and where it is used."""
    info = item.get("info") or {}
    row: dict = {"id": item["id"], "kind": item["kind"], "name": item["name"], "duration": _r(info.get("duration"))}
    size = display_size(item) if item["kind"] == "video" else None
    if size:
        row["size"] = f"{size[0]}x{size[1]}"
        row["fps"] = _r(info.get("fps"))
        row["sound"] = info.get("hasAudio", False)
    status = item.get("status")
    if status == "ready":
        row["prep"] = "ready"
    elif status == "working":
        row["prep"] = f"working {round(item.get('progress', 0) * 100)}%"
    else:
        row["prep"] = status
    if item.get("error"):
        row["error"] = item["error"]
    analysis = item.get("analysis") or {}
    row["analysis"] = analysis.get("status")
    if overview:
        for key in ("speech", "scenes", "opening", "tempo", "bars", "loudest"):
            if overview.get(key) not in (None, ""):
                row[key] = overview[key]
    if item.get("used"):
        row["usedBy"] = item["used"]
    return _drop_none(row)


def media_list(media: list[dict], overview: list[dict], jobs: dict) -> dict:
    by_id = {o["id"]: o for o in overview}
    rows = [media_row(m, by_id.get(m["id"])) for m in media]
    out: dict = {
        "videos": [r for r in rows if r["kind"] == "video"],
        "songs": [r for r in rows if r["kind"] == "song"],
    }
    for group in out.values():
        for r in group:
            del r["kind"]
    # Say once what every item shares (frame rate, sound, prep state…) instead of on each row.
    for key, group in (("allVideos", out["videos"]), ("allSongs", out["songs"])):
        shared = _shared(group, ("size", "fps", "sound", "prep", "analysis"))
        if shared:
            out[key] = shared
            for r in group:
                for k in shared:
                    r.pop(k, None)
    if jobs.get("pending"):
        out["jobsPending"] = jobs["pending"]
    if not jobs.get("ffmpeg", True):
        out["warning"] = "FFmpeg isn't installed, so media can't be prepared."
    return out


def _shared(rows: list[dict], keys: tuple[str, ...]) -> dict:
    """Values that every row (two or more) has in common."""
    if len(rows) < 2:
        return {}
    out = {}
    for k in keys:
        values = {repr(r.get(k)) for r in rows}
        if len(values) == 1 and rows[0].get(k) is not None:
            out[k] = rows[0][k]
    return out


def analysis(data: dict, with_sheet: bool) -> dict:
    """One item's analysis for Claude. The contact sheet is one line unless Claude asked to see it."""
    sheet = data.get("contactSheet")
    if sheet:
        if with_sheet:
            data["contactSheet"] = {"columns": sheet["columns"], "frames": sheet["frames"]}
        else:
            data["contactSheet"] = f"{len(sheet['frames'])} frames; pass contact_sheet=true to see them"
    return data


def clip_length(c: dict) -> float:
    """Seconds a clip lasts on the timeline, after its speed."""
    return (c["out"] - c["in"]) / c.get("speed", 1)


def timeline(t: dict, names: dict[str, str]) -> dict:
    """The sequence with each clip's place on the timeline, and every audio track."""
    seq = []
    pos = 0.0
    for c in t["sequence"]:
        length = clip_length(c)
        row = {
            "id": c["id"], "name": names.get(c["source"], c["source"]), "source": c["source"],
            "start": _r(pos), "end": _r(pos + length), "in": _r(c["in"]), "out": _r(c["out"]),
        }  # fmt: skip
        if abs(c.get("speed", 1) - 1) > 1e-6:
            row["speed"] = c["speed"]
        if c.get("crop") and any(abs(c["crop"][k] - FULL_FRAME[k]) > 1e-6 for k in FULL_FRAME):
            row["crop"] = {k: round(v, 4) for k, v in c["crop"].items()}
        if c.get("speech"):
            row["speech"] = True
        if c.get("setBy"):
            row["setBy"] = c["setBy"]
        seq.append(row)
        pos += length
    audio = t["audio"]
    tracks = []
    for tr in audio["soundtracks"]:
        items = []
        for i in tr["items"]:
            length = i["out"] - i["in"]
            row = {
                "id": i["id"], "name": names.get(i["source"], i["source"]), "source": i["source"],
                "start": _r(i["start"]), "end": _r(i["start"] + length), "in": _r(i["in"]), "out": _r(i["out"]),
            }  # fmt: skip
            if i.get("fadeIn"):
                row["fadeIn"] = _r(i["fadeIn"])
            if i.get("fadeOut"):
                row["fadeOut"] = _r(i["fadeOut"])
            if i.get("setBy"):
                row["setBy"] = i["setBy"]
            items.append(row)
        tracks.append(_drop_none({
            "id": tr["id"], "volume": tr["volume"], "mute": tr["mute"] or None,
            "duck": tr["duck"] if tr["duck"]["on"] else None, "setBy": tr.get("setBy"), "items": items,
        }))  # fmt: skip
    clip_audio = audio["clipAudio"]
    return {
        "project": t["project"],
        "version": t["version"],
        "format": _drop_none(t["format"]),
        "duration": _r(pos),
        "sequence": seq,
        "clipAudio": _drop_none({"volume": clip_audio["volume"], "mute": clip_audio["mute"] or None, "setBy": clip_audio.get("setBy")}),
        "soundtracks": tracks,
    }


def activity_row(e: dict) -> dict:
    row = {"version": e["version"], "who": e["who"], "did": e["label"]}
    if e.get("details"):
        row["details"] = e["details"]
    return row


def change(result: dict, user_changes: list[dict]) -> dict:
    """What a write did: the version it made, its activity line, and any new IDs."""
    entry = result["entry"]
    t = result["timeline"]
    out: dict = {"version": entry["version"], "did": entry["label"]}
    if entry.get("details"):
        out["details"] = entry["details"]
    if result.get("created"):
        out["created"] = result["created"]
    out["duration"] = _r(sum(clip_length(c) for c in t["sequence"]))
    if user_changes:
        out["userChangedFirst"] = [activity_row(e) for e in user_changes]
        out["note"] = (
            "The user edited the timeline since you last looked (userChangedFirst). "
            "Call get_timeline before your next edit and keep their changes."
        )
    return out


def render(r: dict) -> dict:
    """One export, compact: what Claude needs to report on it."""
    out = {
        "id": r["id"], "status": r["status"], "version": r["version"],
        "size": f"{r['width']}x{r['height']}", "fps": r["fps"], "duration": _r(r["duration"]),
        "progress": round(r["progress"], 2) if r["status"] == "working" else None,
        "step": r.get("step"), "path": r.get("path"), "encoder": r.get("encoder"),
        "note": r.get("note"), "error": r.get("error"),
        "took": r.get("seconds"),
    }  # fmt: skip
    return _drop_none(out)
