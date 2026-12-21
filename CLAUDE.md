# Rules for Claude

Kept short on purpose: every session loads this file, so long text here costs tokens.

## How to work
- Think before coding. State your assumptions; ask when a request can be read two ways.
- Keep it simple. Write the least code that does the job; no extra abstractions or options.
- Change only what the task needs. Leave working code, names and layout alone.
- Say how you will check the result, then check it before calling it done.

## This repo
- Real money: several bots place live orders. Keep paper/live switches and their defaults as they are unless asked.
- Don't change `startup.sh`, `requirements.txt` or the folder layout unless asked.
- Tests: `python3 run_all_tests.py --only <name>` while working; the full run once before a pull request.
- `README.md` is long. Search it for the section you need instead of reading it all.
