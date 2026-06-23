# Anki English Vocabulary CLI

A small Anki vocabulary CLI built for reading English news. When you encounter a new word, save the `word + original sentence`; the tool can enrich pronunciation and definitions from Youdao Dictionary, then sync the card to Anki / AnkiDroid.

## Prerequisites

- WSL / Linux shell, or any terminal with Python available
- Python 3.10+
- Desktop Anki
- AnkiConnect Anki add-on (`2055492159`)
- AnkiDroid can review the same cards through AnkiWeb sync

## Recommended Workflow

Start the interactive menu directly:

```bash
python3 vocab_anki.py
```

Menu:

```text
1. Quick add word
2. Edit full card
3. Preview card
4. Pending sync
5. Sync to local Anki
6. Sync to local Anki + AnkiWeb
Ctrl+C to exit
```

`Quick add word` asks once only. Use `|` to separate the word and the original sentence:

```text
chunky | Early Codex was far less capable, and Lopopolo found himself acting as what he called a "chunky tool".
take over | The company will take over the unit next month.
```

## Auto Enrichment

Enable auto enrichment:

```bash
python3 vocab_anki.py config --auto-enrich
```

After it is enabled, new words request the Youdao Dictionary web page at `dict.youdao.com` and try to fill:

- Pronunciation
- Part of speech
- English definition
- Chinese meaning

If enrichment fails while adding a new word, the tool reports the failure and does not write that word to the local word store.

You can also enrich existing words manually:

```bash
python3 vocab_anki.py enrich chunky
python3 vocab_anki.py enrich
```

## Command Mode

Quick add:

```bash
python3 vocab_anki.py quick "chunky | Early Codex was far less capable, and Lopopolo found himself acting as what he called a chunky tool."
```

Manually edit full card fields:

```bash
python3 vocab_anki.py add chunky \
  --sentence "Early Codex was far less capable, and Lopopolo found himself acting as what he called a chunky tool." \
  --pronunciation "/ˈtʃʌŋki/" \
  --part-of-speech "adj" \
  --english-meaning "short and thick" \
  --chinese-meaning "stocky; thickset; sturdy"
```

Preview a card:

```bash
python3 vocab_anki.py show chunky
```

List pending words:

```bash
python3 vocab_anki.py list --unsynced
```

Sync to desktop Anki:

```bash
python3 vocab_anki.py sync
```

Sync to desktop Anki and then trigger AnkiWeb sync. After that, tap sync in AnkiDroid to review on mobile:

```bash
python3 vocab_anki.py sync --ankiweb
```

If there are no new or updated local notes, the tool prints `Nothing to sync.` and skips AnkiWeb sync.

## Anki Card Format

The current format is one card per word:

- Front: English word, playback button, pronunciation if available
- Back: English word, English definition, example sentence, Chinese meaning

The tool automatically creates a dedicated note type named `Anki Vocab`; it does not modify Anki's built-in `Basic` template.

## Common Commands

```bash
python3 vocab_anki.py list
python3 vocab_anki.py list --recent
python3 vocab_anki.py remove chunky
python3 vocab_anki.py export -o vocab.csv
python3 vocab_anki.py config
```

Update configuration:

```bash
python3 vocab_anki.py config --deck "English News Vocabulary"
python3 vocab_anki.py config --url "http://127.0.0.1:8765"
python3 vocab_anki.py config --auto-enrich
python3 vocab_anki.py config --no-auto-enrich
```

## Field Reference

`add` supports these fields:

- `word`: English word or phrase, required
- `--sentence`: example sentence / original news sentence
- `--pronunciation`: pronunciation or phonetic note
- `--part-of-speech`: part of speech
- `--english-meaning`: English definition
- `--chinese-meaning`: Chinese meaning
- `--no-enrich`: skip the Youdao request for this add operation

Adding the same word again updates the existing local record with the latest provided fields and marks it as pending sync again.

## Data Storage

By default, files are stored in the current directory:

- Configuration: `./config.json`
- Words: `./words.json`

You can temporarily point the tool to another directory with `ANKI_VOCAB_HOME`:

```bash
export ANKI_VOCAB_HOME="$PWD/data"
python3 vocab_anki.py quick "precise | The report gave a precise estimate."
```

