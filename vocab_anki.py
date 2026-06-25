#!/usr/bin/env python3
"""A small CLI to build and sync news-based English vocabulary cards with Anki."""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import signal
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from html import unescape
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

DEFAULT_DECK = "English Vocabulary"
DEFAULT_MODEL = "Anki Vocab"
DEFAULT_ANKICONNECT_URL = "http://127.0.0.1:8765"
WORD_PATTERN = re.compile(r"^[A-Za-z][A-Za-z' -]*$")
VOCAB_MODEL = "Anki Vocab"
FRONT_FIELD = "Word"
PRONUNCIATION_FIELD = "Pronunciation"
BACK_FIELD = "Details"


def handle_interrupt(signum: int, frame: Any) -> None:
    print("\nExited.")
    raise SystemExit(0)


def app_dir() -> Path:
    override = os.environ.get("ANKI_VOCAB_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return Path.cwd()


DATA_DIR = app_dir()
WORDS_FILE = DATA_DIR / "words.json"
CONFIG_FILE = DATA_DIR / "config.json"


@dataclass
class Config:
    deck: str = DEFAULT_DECK
    model: str = DEFAULT_MODEL
    anki_connect_url: str = DEFAULT_ANKICONNECT_URL
    auto_enrich: bool = False


@dataclass
class WordEntry:
    word: str
    sentence: str = ""
    pronunciation: str = ""
    part_of_speech: str = ""
    chinese_meaning: str = ""
    english_meaning: str = ""
    added_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    synced_at: str | None = None
    anki_note_id: int | None = None


def ensure_data_dir() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def load_config() -> Config:
    ensure_data_dir()
    if not CONFIG_FILE.exists():
        config = Config()
        save_config(config)
        return config
    with CONFIG_FILE.open("r", encoding="utf-8") as file:
        raw = json.load(file)
    return Config(**{**asdict(Config()), **raw})


def save_config(config: Config) -> None:
    ensure_data_dir()
    with CONFIG_FILE.open("w", encoding="utf-8") as file:
        json.dump(asdict(config), file, ensure_ascii=False, indent=2)
        file.write("\n")


def entry_from_raw(raw: dict[str, Any]) -> WordEntry:
    legacy_map = {
        "meaning": "chinese_meaning",
        "example": "sentence",
    }
    normalized = dict(raw)
    for old_key, new_key in legacy_map.items():
        if old_key in normalized and new_key not in normalized:
            normalized[new_key] = normalized.pop(old_key)
    allowed = set(WordEntry.__dataclass_fields__)
    return WordEntry(**{key: value for key, value in normalized.items() if key in allowed})


def load_words() -> dict[str, WordEntry]:
    ensure_data_dir()
    if not WORDS_FILE.exists():
        return {}
    with WORDS_FILE.open("r", encoding="utf-8") as file:
        raw = json.load(file)
    return {key: entry_from_raw(value) for key, value in raw.items()}


def save_words(words: dict[str, WordEntry]) -> None:
    ensure_data_dir()
    payload = {key: asdict(value) for key, value in sorted(words.items())}
    with WORDS_FILE.open("w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
        file.write("\n")


def normalize_word(word: str) -> str:
    return " ".join(word.strip().split()).lower()


def validate_word(word: str) -> None:
    if not word:
        raise ValueError("word cannot be empty")
    if not WORD_PATTERN.match(word):
        raise ValueError("word should contain English letters, spaces, apostrophes, or hyphens only")



def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def update_text(current: str, incoming: str | None) -> str:
    return current if incoming is None else incoming


def is_blank(value: str) -> bool:
    return not value.strip()



def normalize_pronunciation(value: str) -> str:
    value = value.strip()
    value = re.sub(r"^/\s*", "/", value)
    value = re.sub(r"\s*/$", "/", value)
    if not value:
        return ""
    if value.startswith("/") and value.endswith("/"):
        return value
    return f"/{value.strip('/')}/"




def youdao_page_request(word: str) -> str:
    query = urllib.parse.urlencode({"word": word, "lang": "en"})
    url = "https://dict.youdao.com/result?" + query
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            return response.read().decode("utf-8", errors="replace")
    except urllib.error.URLError as exc:
        raise RuntimeError("Cannot reach dict.youdao.com.") from exc


def strip_html(value: str) -> str:
    value = re.sub(r"<[^>]+>", "", value)
    value = unescape(value)
    return " ".join(value.split())


def decode_js_string(value: str) -> str:
    try:
        return json.loads('"' + value.replace('"', '\\"') + '"')
    except json.JSONDecodeError:
        return re.sub(r"\\u([0-9a-fA-F]{4})", lambda match: chr(int(match.group(1), 16)), value)


def english_prefix(value: str) -> str:
    value = strip_html(value)
    value = re.split(r"[\u4e00-\u9fff]", value, maxsplit=1)[0].strip()
    return value.rstrip(";；,， ")


def looks_like_english_definition(value: str) -> bool:
    words = re.findall(r"[A-Za-z]+", value)
    return len(words) >= 3 and bool(re.search(r"\b(is|are|to|a|an|the|involving|used|having)\b", value, re.I))


def parse_youdao_english_meaning(html: str) -> str:
    for match in re.finditer(r'tran:"((?:\\.|[^"\\])*)"', html):
        candidate = english_prefix(decode_js_string(match.group(1)))
        if looks_like_english_definition(candidate):
            return candidate
    return ""


def parse_youdao_page(html: str) -> dict[str, str]:
    phonetic_match = re.search(r'class="phonetic"[^>]*>(.*?)</span>', html, re.S)
    pronunciation = normalize_pronunciation(strip_html(phonetic_match.group(1))) if phonetic_match else ""
    explanations: list[tuple[str, str]] = []
    for item in re.finditer(r'<li class="word-exp"[^>]*>(.*?)</li>', html, re.S):
        block = item.group(1)
        pos_match = re.search(r'class="pos"[^>]*>(.*?)</span>', block, re.S)
        trans_match = re.search(r'class="trans"[^>]*>(.*?)</span>', block, re.S)
        part_of_speech = strip_html(pos_match.group(1)).rstrip(".") if pos_match else ""
        translation = strip_html(trans_match.group(1)) if trans_match else strip_html(block)
        if translation:
            explanations.append((part_of_speech, translation))
    first_pos = next((pos for pos, _ in explanations if pos), "")
    chinese_meaning = "；".join(
        f"{pos}. {translation}" if pos else translation for pos, translation in explanations[:3]
    )
    return {
        "pronunciation": pronunciation,
        "part_of_speech": first_pos,
        "chinese_meaning": chinese_meaning,
        "english_meaning": parse_youdao_english_meaning(html),
    }


def enrich_entry_from_youdao_page(entry: WordEntry) -> bool:
    parsed = parse_youdao_page(youdao_page_request(entry.word))
    changed = False
    if is_blank(entry.pronunciation) and parsed["pronunciation"]:
        entry.pronunciation = parsed["pronunciation"]
        changed = True
    if is_blank(entry.part_of_speech) and parsed["part_of_speech"]:
        entry.part_of_speech = parsed["part_of_speech"]
        changed = True
    if is_blank(entry.chinese_meaning) and parsed["chinese_meaning"]:
        entry.chinese_meaning = parsed["chinese_meaning"]
        changed = True
    if is_blank(entry.english_meaning) and parsed["english_meaning"]:
        entry.english_meaning = parsed["english_meaning"]
        changed = True
    return changed


def enrich_entry(entry: WordEntry, quiet: bool = False) -> bool | None:
    changed = False
    try:
        changed = enrich_entry_from_youdao_page(entry) or changed
    except RuntimeError as exc:
        if not quiet:
            print(f"Warning: {exc}", file=sys.stderr)
        return None
    if changed:
        entry.updated_at = now_iso()
        entry.synced_at = None
    return changed



def enrich_words(words: dict[str, WordEntry], selected_word: str | None = None) -> int:
    entries = [words[selected_word]] if selected_word else list(words.values())
    changed = 0
    for entry in entries:
        if enrich_entry(entry):
            changed += 1
    return changed


def cmd_add(args: argparse.Namespace) -> int:
    word = normalize_word(args.word)
    validate_word(word)
    words = load_words()
    entry = words.get(word)
    is_new_entry = entry is None
    if entry:
        entry.sentence = update_text(entry.sentence, args.sentence)
        entry.pronunciation = update_text(entry.pronunciation, args.pronunciation)
        entry.part_of_speech = update_text(entry.part_of_speech, args.part_of_speech)
        entry.chinese_meaning = update_text(entry.chinese_meaning, args.chinese_meaning)
        entry.english_meaning = update_text(entry.english_meaning, args.english_meaning)
        entry.updated_at = now_iso()
        entry.synced_at = None
        action = "Updated"
    else:
        entry = WordEntry(
            word=word,
            sentence=args.sentence or "",
            pronunciation=args.pronunciation or "",
            part_of_speech=args.part_of_speech or "",
            chinese_meaning=args.chinese_meaning or "",
            english_meaning=args.english_meaning or "",
        )
        words[word] = entry
        action = "Added"
    config = load_config()
    if config.auto_enrich and not getattr(args, "no_enrich", False):
        enriched = enrich_entry(entry, quiet=is_new_entry)
        if enriched is None and is_new_entry:
            print(f"Fetch failed: {word}. Not added.", file=sys.stderr)
            return 1
        if enriched is False and is_new_entry:
            print(f"Fetch found no dictionary data: {word}. Not added.", file=sys.stderr)
            return 1
        if enriched:
            print(f"Auto-enriched: {word}")
    save_words(words)
    print(f"{action}: {word}")
    if not entry.sentence:
        print("Tip: add --sentence to keep the original news context.")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    word = normalize_word(args.word)
    entry = load_words().get(word)
    if not entry:
        print(f"Not found: {word}", file=sys.stderr)
        return 1
    print(render_card_text(entry))
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    words = load_words()
    entries = list(words.values())
    if args.unsynced:
        entries = [entry for entry in entries if not entry.synced_at]
    if not entries:
        print("No words yet.")
        return 0
    entries.sort(key=lambda entry: entry.added_at, reverse=args.recent)
    for entry in entries:
        status = "synced" if entry.synced_at else "pending"
        meaning = f" - {entry.chinese_meaning}" if entry.chinese_meaning else ""
        print(f"{entry.word}{meaning} ({status})")
    return 0


def cmd_remove(args: argparse.Namespace) -> int:
    word = normalize_word(args.word)
    words = load_words()
    if word not in words:
        print(f"Not found: {word}", file=sys.stderr)
        return 1
    del words[word]
    save_words(words)
    print(f"Removed: {word}")
    return 0


def cmd_config(args: argparse.Namespace) -> int:
    config = load_config()
    changed = False
    if args.deck:
        config.deck = args.deck
        changed = True
    if args.model:
        config.model = args.model
        changed = True
    if args.url:
        config.anki_connect_url = args.url.rstrip("/")
        changed = True
    if args.auto_enrich is not None:
        config.auto_enrich = args.auto_enrich
        changed = True
    if changed:
        save_config(config)
        print("Config updated.")
    print(f"deck: {config.deck}")
    print(f"model: {config.model}")
    print(f"anki_connect_url: {config.anki_connect_url}")
    print(f"auto_enrich: {config.auto_enrich}")
    print(f"data_dir: {DATA_DIR}")
    return 0


def mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return value[:4] + "*" * (len(value) - 8) + value[-4:]


def cmd_enrich(args: argparse.Namespace) -> int:
    word = normalize_word(args.word) if args.word else None
    words = load_words()
    if word and word not in words:
        print(f"Not found: {word}", file=sys.stderr)
        return 1
    changed = enrich_words(words, word)
    save_words(words)
    print(f"Enriched {changed} word(s).")
    return 0


def csv_row(entry: WordEntry) -> dict[str, str]:
    return {
        "word": entry.word,
        "pronunciation": entry.pronunciation,
        "part_of_speech": entry.part_of_speech,
        "sentence": entry.sentence,
        "chinese_meaning": entry.chinese_meaning,
        "english_meaning": entry.english_meaning,
        "added_at": entry.added_at,
    }


def cmd_export(args: argparse.Namespace) -> int:
    words = load_words()
    output = Path(args.output).expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(csv_row(WordEntry("sample")).keys()))
        writer.writeheader()
        for entry in sorted(words.values(), key=lambda item: item.word):
            writer.writerow(csv_row(entry))
    print(f"Exported {len(words)} words to {output}")
    return 0


def anki_request(url: str, action: str, params: dict[str, Any] | None = None) -> Any:
    payload = json.dumps({"action": action, "version": 6, "params": params or {}}).encode("utf-8")
    request = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise RuntimeError(
            "Cannot reach AnkiConnect. Open Anki, install/enable AnkiConnect, then retry."
        ) from exc
    if result.get("error"):
        raise RuntimeError(str(result["error"]))
    return result.get("result")


def ensure_deck(url: str, deck: str) -> None:
    anki_request(url, "createDeck", {"deck": deck})


def sync_ankiweb(url: str) -> None:
    anki_request(url, "sync")


def try_sync_ankiweb(url: str) -> bool:
    try:
        sync_ankiweb(url)
    except RuntimeError as exc:
        print(f"AnkiWeb sync failed: {exc}", file=sys.stderr)
        return False
    print("AnkiWeb sync started.")
    return True


def ensure_vocab_model(url: str) -> tuple[str, str, str, str]:
    models = anki_request(url, "modelNames")
    if VOCAB_MODEL not in models:
        anki_request(
            url,
            "createModel",
            {
                "modelName": VOCAB_MODEL,
                "inOrderFields": [FRONT_FIELD, PRONUNCIATION_FIELD, BACK_FIELD],
                "css": CARD_CSS,
                "cardTemplates": [vocab_card_template_for_create()],
            },
        )
    else:
        ensure_vocab_fields(url)
        ensure_card_style(url, VOCAB_MODEL)
        ensure_card_template(url)
    return VOCAB_MODEL, FRONT_FIELD, PRONUNCIATION_FIELD, BACK_FIELD


def ensure_vocab_fields(url: str) -> None:
    fields = anki_request(url, "modelFieldNames", {"modelName": VOCAB_MODEL})
    if PRONUNCIATION_FIELD not in fields:
        anki_request(url, "modelFieldAdd", {"modelName": VOCAB_MODEL, "fieldName": PRONUNCIATION_FIELD})


def vocab_card_template_front() -> str:
    return (
        f"<div class='av-card av-front'>"
        f"<div class='av-word' id='av-word'>{{{{{FRONT_FIELD}}}}}</div>"
        f"{{{{#{PRONUNCIATION_FIELD}}}}}<div class='av-pron'>{{{{{PRONUNCIATION_FIELD}}}}}</div>{{{{/{PRONUNCIATION_FIELD}}}}}"
        f"<div class='av-audio'>{{{{tts en_US voices=Apple_Samantha,Microsoft_Zira,Google_US_English:{FRONT_FIELD}}}}}</div>"
        f"<script>"
        f"(function(){{"
        f"var el=document.getElementById('av-word');"
        f"var text=el.textContent.trim();"
        f"var len=text.length;"
        f"var w=el.parentElement.clientWidth*0.92;"
        f"var size=Math.floor(w/(len*0.40));"
        f"size=Math.max(42,Math.min(68,size));"
        f"el.style.fontSize=size+'px';"
        f"}})();"
        f"</script>"
        f"</div>"
    )


def vocab_card_template_back() -> str:
    return f"{{{{{BACK_FIELD}}}}}"


def vocab_card_template_for_create() -> dict[str, str]:
    return {
        "Name": "Card 1",
        "Front": vocab_card_template_front(),
        "Back": vocab_card_template_back(),
    }


def vocab_card_template_for_update() -> dict[str, str]:
    return {
        "Front": vocab_card_template_front(),
        "Back": vocab_card_template_back(),
    }


def ensure_card_template(url: str) -> None:
    anki_request(url, "updateModelTemplates", {"model": {"name": VOCAB_MODEL, "templates": {"Card 1": vocab_card_template_for_update()}}})


def ensure_card_style(url: str, model: str) -> None:
    anki_request(url, "updateModelStyling", {"model": {"name": model, "css": CARD_CSS}})


CARD_CSS = """
.card {
  background: #000;
  color: #aefcff;
  font-family: Arial, Helvetica, sans-serif;
  font-size: 28px;
  line-height: 1.35;
  text-align: left;
}
.av-card {
  box-sizing: border-box;
  min-height: 100vh;
  padding: 22px 24px 36px;
  background: #000;
}
.av-front {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: flex-start;
  text-align: center;
}
.av-word {
  margin: 110px 0 26px;
  padding: 0 12px;
  color: #ff75d8;
  font-size: 64px;
  font-weight: 700;
  line-height: 1.15;
  overflow-wrap: break-word;
  max-width: 100%;
  box-sizing: border-box;
}
.av-pron {
  margin: 18px 0 0;
  padding-top: 28px;
  width: 100%;
  border-top: 2px solid #ddd;
  color: #ff75d8;
  font-size: 30px;
  text-align: center;
}
.av-back-word {
  padding: 12px 0 16px;
  border-bottom: 2px solid #ddd;
  color: #ff75d8;
  font-size: 30px;
  font-weight: 700;
  text-align: center;
}
.av-back .av-pron {
  margin: 0;
  padding: 14px 0;
  border-top: 0;
  border-bottom: 2px solid #ddd;
  font-size: 26px;
}
.av-back section {
  padding: 18px 0;
  border-bottom: 2px solid #ddd;
}
.av-back h3 {
  margin: 0 0 8px;
  color: #00bfc4;
  font-size: 20px;
  font-weight: 700;
  letter-spacing: .02em;
  text-transform: uppercase;
}
.av-back section > div {
  color: #aefcff;
  font-size: 24px;
  line-height: 1.42;
}
.av-meaning > div::before {
  content: "Meaning: ";
  color: #00bfc4;
}
.av-meaning h3,
.av-example h3 {
  display: none;
}
.av-example > div::before {
  content: "→ Example: ";
  color: #aefcff;
}
.av-example b {
  color: #fff;
  font-weight: 800;
}
.av-list ul {
  margin: 0;
  padding-left: 28px;
}
.av-empty {
  padding: 22px 0;
  border-bottom: 2px solid #ddd;
  color: #aefcff;
  font-size: 24px;
}
""".strip()


def note_payload(
    config: Config,
    entry: WordEntry,
    model: str,
    front_field: str,
    pronunciation_field: str,
    back_field: str,
) -> dict[str, Any]:
    return {
        "deckName": config.deck,
        "modelName": model,
        "fields": note_fields(entry, front_field, pronunciation_field, back_field),
        "options": {"allowDuplicate": False, "duplicateScope": "deck"},
    }


def note_fields(entry: WordEntry, front_field: str, pronunciation_field: str, back_field: str) -> dict[str, str]:
    return {
        front_field: html_escape(entry.word),
        pronunciation_field: html_escape(entry.pronunciation),
        back_field: render_back_html(entry),
    }


def update_note_fields(url: str, note_id: int, fields: dict[str, str]) -> None:
    anki_request(url, "updateNoteFields", {"note": {"id": note_id, "fields": fields}})


def render_card_text(entry: WordEntry) -> str:
    lines = [entry.word]
    headline = " ".join(part for part in [entry.pronunciation, entry.part_of_speech] if part)
    if headline:
        lines.append(headline)
    sections = [
        ("English Definition", entry.english_meaning),
        ("Example", entry.sentence),
        ("Chinese Meaning", entry.chinese_meaning),
    ]
    for title, value in sections:
        if value:
            lines.extend(["", f"{title}：", value])
    return "\n".join(lines)


def render_back_html(entry: WordEntry) -> str:
    sections = [
        render_definition(entry),
        render_html_section("Example", highlight_word(entry.sentence, entry.word), "av-example") if entry.sentence else "",
        render_html_section("Chinese Meaning", html_escape(entry.chinese_meaning), "av-meaning-cn") if entry.chinese_meaning else "",
    ]
    body = "".join(section for section in sections if section)
    if not body:
        body = "<div class='av-empty'>Saved for now. Add definitions, examples, and collocations later.</div>"
    return "".join(
        [
            "<div class='av-card av-back'>",
            f"<div class='av-back-word'>{html_escape(entry.word)}</div>",
            body,
            "</div>",
        ]
    )


def render_definition(entry: WordEntry) -> str:
    meaning = entry.english_meaning
    if not meaning:
        return ""
    return render_html_section("Meaning", html_escape(meaning), "av-meaning")


def highlight_word(sentence: str, word: str) -> str:
    escaped_sentence = html_escape(sentence)
    pattern = re.compile(rf"\b({re.escape(html_escape(word))})\b", re.IGNORECASE)
    return pattern.sub(r"<b>\1</b>", escaped_sentence)


def render_html_section(title: str, value: str, class_name: str = "") -> str:
    class_attr = f" class='{class_name}'" if class_name else ""
    return f"<section{class_attr}><h3>{html_escape(title)}</h3><div>{value}</div></section>"



def html_escape(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def cmd_sync(args: argparse.Namespace) -> int:
    config = load_config()
    words = load_words()
    entries = [entry for entry in words.values() if args.all or not entry.synced_at]
    if not entries:
        print("Nothing to sync.")
        if args.ankiweb:
            print("AnkiWeb sync skipped because there are no local note changes.")
        return 0
    ensure_deck(config.anki_connect_url, config.deck)
    model, front_field, pronunciation_field, back_field = ensure_vocab_model(config.anki_connect_url)
    synced = 0
    updated = 0
    skipped = 0
    for entry in sorted(entries, key=lambda item: item.word):
        if entry.anki_note_id:
            update_note_fields(
                config.anki_connect_url,
                entry.anki_note_id,
                note_fields(entry, front_field, pronunciation_field, back_field),
            )
            entry.synced_at = now_iso()
            updated += 1
            continue
        note_id = anki_request(
            config.anki_connect_url,
            "addNote",
            {"note": note_payload(config, entry, model, front_field, pronunciation_field, back_field)},
        )
        if note_id is None:
            skipped += 1
            entry.synced_at = now_iso()
            continue
        entry.anki_note_id = int(note_id)
        entry.synced_at = now_iso()
        synced += 1
    save_words(words)
    print(f"Synced {synced} words. Updated {updated} existing notes. Skipped {skipped} duplicates.")
    if args.ankiweb:
        try_sync_ankiweb(config.anki_connect_url)
    return 0


def ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    value = input(f"{prompt}{suffix}: ").strip()
    return value or default


def optional(value: str) -> str | None:
    return value or None


def parse_quick_input(value: str) -> tuple[str, str | None]:
    text = value.strip()
    if not text:
        return "", None

    quoted_match = re.match(r"^[\"'“‘](.+?)[\"'”’]\s+(.+)$", text)
    if quoted_match:
        return quoted_match.group(1).strip(), quoted_match.group(2).strip()

    for separator in ("\t", " | ", "｜", " -- ", " — ", " – ", " - ", "：", ":"):
        if separator in text:
            word, sentence = text.split(separator, 1)
            word = word.strip()
            if WORD_PATTERN.match(word):
                return word, sentence.strip() or None

    parts = text.split(maxsplit=1)
    if len(parts) == 1:
        return parts[0], None
    return parts[0], parts[1].strip()


def quick_add_args(word: str, sentence: str | None) -> argparse.Namespace:
    return argparse.Namespace(
        word=word,
        sentence=sentence,
        pronunciation=None,
        part_of_speech=None,
        chinese_meaning=None,
        english_meaning=None,
        no_enrich=False,
    )


def pause() -> None:
    try:
        input("\nPress Enter to return to the menu...")
    except KeyboardInterrupt:
        print()
        raise


def interactive_add() -> int:
    print("\nEdit full card fields")
    print("Add pronunciation, part of speech, definitions, and examples. Press Enter to skip any field.")
    word = ask("Word")
    if not word:
        print("Canceled.")
        return 0
    args = argparse.Namespace(
        word=word,
        sentence=optional(ask("Example")),
        pronunciation=optional(ask("Pronunciation")),
        part_of_speech=optional(ask("Part of speech, e.g. adj/noun/verb")),
        chinese_meaning=optional(ask("Chinese Meaning")),
        english_meaning=optional(ask("English Definition")),
        no_enrich=True,
    )
    return cmd_add(args)


def interactive_quick_add() -> int:
    print("\nQuick add: enter a word plus the original sentence")
    print("Example: impose | The government decided to impose new tariffs.")
    print("For phrases, use the separator: take over | The company will take over the unit.")
    raw = ask("Word + original sentence")
    word, sentence = parse_quick_input(raw)
    if not word:
        print("Canceled.")
        return 0
    return cmd_add(quick_add_args(word, sentence))


def cmd_quick(args: argparse.Namespace) -> int:
    word, sentence = parse_quick_input(" ".join(args.text))
    if not word:
        raise ValueError("quick input cannot be empty")
    return cmd_add(quick_add_args(word, sentence))


def interactive_show() -> int:
    word = ask("Word to preview")
    if not word:
        print("Canceled.")
        return 0
    return cmd_show(argparse.Namespace(word=word))


def interactive_menu() -> int:
    actions = {
        "1": ("Quick add word", interactive_quick_add, True),
        "2": ("Edit full card", interactive_add, True),
        "3": ("Preview card", interactive_show, True),
        "4": ("Pending sync", lambda: cmd_list(argparse.Namespace(unsynced=True, recent=True)), True),
        "5": ("Sync to local Anki", lambda: cmd_sync(argparse.Namespace(all=False, ankiweb=False)), True),
        "6": ("Sync to local Anki + AnkiWeb", lambda: cmd_sync(argparse.Namespace(all=False, ankiweb=True)), True),
    }
    try:
        while True:
            print("\n=== Anki English News Vocabulary ===")
            for key, (label, _, _) in actions.items():
                print(f"{key}. {label}")
            print("Ctrl+C to exit")
            choice = input("Choose an option: ").strip()
            action = actions.get(choice)
            if not action:
                print("Invalid option. Please try again.")
                continue
            _, func, should_pause = action
            try:
                if func:
                    func()
            except ValueError as exc:
                print(f"Error: {exc}", file=sys.stderr)
            except RuntimeError as exc:
                print(f"Error: {exc}", file=sys.stderr)
            if should_pause:
                pause()
    except (KeyboardInterrupt, EOFError):
        print("\nExited.")
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build and sync news-based English vocabulary cards with Anki.")
    subparsers = parser.add_subparsers(dest="command")

    add_parser = subparsers.add_parser("add", help="add or update a news vocabulary card")
    add_parser.add_argument("word", help="English word or phrase")
    add_parser.add_argument("-s", "--sentence", help="original news sentence")
    add_parser.add_argument("-p", "--pronunciation", help="pronunciation or phonetic note")
    add_parser.add_argument("--part-of-speech", help="part of speech, e.g. verb")
    add_parser.add_argument("-m", "--chinese-meaning", help="Chinese meanings")
    add_parser.add_argument("--english-meaning", help="English definition")
    add_parser.add_argument("--no-enrich", action="store_true", help="do not auto-enrich this word")
    add_parser.set_defaults(func=cmd_add)

    quick_parser = subparsers.add_parser("quick", help="add a word and sentence from one line")
    quick_parser.add_argument("text", nargs="+", help="one-line input, e.g. 'impose | The government imposed tariffs.'")
    quick_parser.set_defaults(func=cmd_quick)

    enrich_parser = subparsers.add_parser("enrich", help="fill pronunciation and meanings through dict.youdao.com")
    enrich_parser.add_argument("word", nargs="?", help="word to enrich; omit to enrich all saved words")
    enrich_parser.set_defaults(func=cmd_enrich)

    show_parser = subparsers.add_parser("show", help="preview one card")
    show_parser.add_argument("word")
    show_parser.set_defaults(func=cmd_show)

    list_parser = subparsers.add_parser("list", help="list saved words")
    list_parser.add_argument("--unsynced", action="store_true", help="show only pending words")
    list_parser.add_argument("--recent", action="store_true", help="show newest words first")
    list_parser.set_defaults(func=cmd_list)

    remove_parser = subparsers.add_parser("remove", help="remove a word locally")
    remove_parser.add_argument("word")
    remove_parser.set_defaults(func=cmd_remove)

    sync_parser = subparsers.add_parser("sync", help="sync pending words to desktop Anki through AnkiConnect")
    sync_parser.add_argument("--all", action="store_true", help="sync every word, not only pending ones")
    sync_parser.add_argument("--ankiweb", action="store_true", help="trigger desktop Anki to sync with AnkiWeb after adding notes")
    sync_parser.set_defaults(func=cmd_sync)

    export_parser = subparsers.add_parser("export", help="export words to CSV for manual Anki import")
    export_parser.add_argument("-o", "--output", default="vocab.csv", help="output CSV path")
    export_parser.set_defaults(func=cmd_export)

    config_parser = subparsers.add_parser("config", help="show or update configuration")
    config_parser.add_argument("--deck", help="Anki deck name")
    config_parser.add_argument("--model", help="Anki note type/model name")
    config_parser.add_argument("--url", help="AnkiConnect URL")
    enrich_group = config_parser.add_mutually_exclusive_group()
    enrich_group.add_argument("--auto-enrich", dest="auto_enrich", action="store_true", help="auto-enrich quick/add entries")
    enrich_group.add_argument("--no-auto-enrich", dest="auto_enrich", action="store_false", help="disable auto-enrich")
    config_parser.set_defaults(auto_enrich=None)
    config_parser.set_defaults(func=cmd_config)

    return parser


def main(argv: list[str] | None = None) -> int:
    signal.signal(signal.SIGINT, handle_interrupt)
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        return interactive_menu()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("\nExited.", file=sys.stderr)
        return 130
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
