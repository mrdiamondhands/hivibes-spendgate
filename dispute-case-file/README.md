# dispute-case-file

**Status: v0.1, early, not production-tested.**

**Not legal advice. Not arbitration. This tool makes no rulings.**

dispute-case-file is a local command-line tool and open JSON format. It assembles one dispute into one organized, hash-chained case file. A named human records any finding. The tool never decides a case and never suggests an outcome.

## What the file holds

- Case id, opened date, and parties by role. Personal names are stored only when the party agrees.
- What is disputed, in the complainant's words.
- Evidence from spendgate, action-refusal-log, or ksdrill, attached by SHA-256 hash.
- A timeline built from the evidence timestamps.
- The agent plan, if the evidence logged one.
- Status values from the override-log set: `none`, `requested`, `under_review`, `upheld`, `overturned`, `withdrawn`.
- A human finding: what happened, which agent and version, which control failed, who approved what, money or data affected, the fix, who pays, re-test date, reviewer role, and date.
- Appeal steps, in order: client, then the named human final say, then counsel or arbitration.
- A hash chain across the whole file.

Original records are never edited. A correction is a new appended record:

```bash
python3 -m dispute_case_file correct --case-dir .dcf --record-id RECORD_ID --note "what changed"
```

Do not put passwords, card numbers, or ID documents in the file.

## Written-finding target

The tool tracks a written-finding target of 72 hours, or 24 hours when the case is marked urgent. It reports whether that target is still open, overdue, or late. It does not write the finding.

## Commands

```bash
cd dispute-case-file
export PYTHONPATH=src
python3 -m dispute_case_file open --case-dir .dcf \
  --complainant-role client --respondent-role operator \
  --dispute "the agent paid the wrong vendor"

python3 -m dispute_case_file add-evidence --case-dir .dcf \
  --source spendgate --hash HASH --file ../.spendgate/decisions.jsonl

python3 -m dispute_case_file timeline --case-dir .dcf
python3 -m dispute_case_file timing --case-dir .dcf
python3 -m dispute_case_file finding --case-dir .dcf \
  --what-happened "..." --agent-and-version "..." --control-failed "..." \
  --who-approved-what "..." --money-or-data-affected "..." --fix "..." \
  --who-pays "..." --retest-date "2027-01-07" --reviewer-role reviewer \
  --finding-date 2026-12-31
python3 -m dispute_case_file appeal --case-dir .dcf --step client \
  --by-role client --status requested --note "please review"
python3 -m dispute_case_file correct --case-dir .dcf --record-id RECORD_ID \
  --note "complainant clarified the vendor name"
python3 -m dispute_case_file verify --case-dir .dcf
python3 -m dispute_case_file export --case-dir .dcf --out case.json
python3 -m unittest discover -s tests -t . -v
```

`decide` is an alias for `finding`. It still stores only the fields a human typed.

Every CLI response repeats: not legal advice, not arbitration, and the tool makes no rulings.

## Schema

`schemas/case-file.schema.json` is the open export format.

## Release checksums

```bash
python3 scripts/write_sha256sums.py
sha256sum -c SHA256SUMS
```

## Limits of v0.1

- The tool records what people and evidence files entered. It does not hear a case or issue a ruling.
- A hash chain shows later edits, deletions, and reordering. It does not replace a head hash kept somewhere else.
- This is an early local tool. It has not been production-tested.

## License

MIT License. Copyright (c) 2026-2027 Hi Vibes LLC. See `LICENSE`.

[Hi Vibes LLC](https://hivibesllc.com) · [Source on GitHub](https://github.com/mrdiamondhands/hivibes-spendgate/tree/main/dispute-case-file)
