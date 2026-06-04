# pr-blast-radius

![Python](https://img.shields.io/badge/python-3.9%2B-blue) ![License](https://img.shields.io/badge/license-MIT-green) ![stdlib only](https://img.shields.io/badge/dependencies-stdlib%20only-brightgreen)

**Rank changed functions in a PR by their call-graph blast radius — so you review the riskiest code first.**

When reviewing a pull request, not all changed functions carry the same risk. A helper function called from one place is low risk; a validation utility called from 30 different modules is high risk. `pr-blast-radius` parses your git diff, builds an AST call graph, and ranks each changed function by how many other functions transitively call it.

```
pr-blast-radius: computing call-graph impact of changed functions
  Computing diff: main...feature/refactor-validation
  Found 4 changed function(s) across 2 file(s)
  Building call graph from repo: /home/user/myproject

=================================================================
  PR Blast Radius Report — Review these first!
=================================================================
  Rank  Function                       Blast Radius  File
  ----  ------------------------------  ------------  --------------------
  #1    validate                           18 callers  validators.py
         └─ called by: save, load, import_csv, bulk_update, sync_webhook
  #2    check_schema                        9 callers  validators.py
         └─ called by: validate, pre_save, admin_import
  #3    write_db                            3 callers  database.py
         └─ called by: save, batch_write, migrate
  #4    fetch_remote                        0 callers  api_client.py

  Changed functions: 4 | Total blast surface: 30 transitive callers

  ⚠  Highest risk: validate() touches 18 transitive callers.
     Review validators.py carefully.
=================================================================
```

## How it works

1. **Diff parsing** — extracts which Python functions were added/changed in the diff
2. **Call graph construction** — walks the entire repo with Python's `ast` module to map who calls what
3. **BFS traversal** — from each changed function, traverses the reverse call graph to find all transitive callers
4. **Ranked report** — sorts changed functions by blast radius (most impactful first)

## Install

No dependencies — pure Python 3.9+ stdlib.

```bash
git clone https://github.com/sushii15/pr-blast-radius.git
cd pr-blast-radius
```

## Usage

```bash
# Compare a feature branch to main
python blast_radius.py --repo /path/to/project --base main --head feature/my-pr

# Use HEAD vs HEAD~1 (last commit) — default
python blast_radius.py --repo .

# From a saved unified diff file
python blast_radius.py --diff changes.diff --repo .

# Ad-hoc: directly specify file and functions
python blast_radius.py --file mymodule.py --functions parse,validate,save
```

### Options

| Flag | Default | Description |
|------|---------|-------------|
| `--repo` | `.` | Path to git repository |
| `--base` | `HEAD~1` | Base branch or commit |
| `--head` | `HEAD` | Head branch or commit |
| `--diff` | — | Use saved unified diff file instead of git |
| `--file` | — | Ad-hoc mode: Python file to analyze |
| `--functions` | — | Ad-hoc mode: comma-separated function names |
| `--top` | `10` | Number of results to display |

## Example: generate a diff and analyze it

```bash
cd my-project
git diff main...my-feature -- '*.py' > pr.diff
python /path/to/blast_radius.py --diff pr.diff --repo .
```

## Run the tests

```bash
python -m unittest tests.test_blast_radius -v
```

## Why this matters

Code review effort is finite. Spending 20 minutes reviewing a 5-line change to a leaf utility is often wasted; spending 5 minutes skimming a change to a core validation function called from everywhere is dangerous. `pr-blast-radius` makes the risk surface of a PR explicit and quantified.

## Contributing

Ideas for extensions:
- Class method support (currently tracks bare function names)
- Cross-file call tracking with import resolution
- GitHub Actions integration — post blast radius as a PR comment
- JSON output mode for CI integration

```bash
git clone https://github.com/sushii15/pr-blast-radius.git
python -m unittest tests.test_blast_radius -v
```

## License

MIT © 2026 sushii15
