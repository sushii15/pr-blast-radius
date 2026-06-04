"""
pr-blast-radius: Analyze a git diff to rank changed functions by their
call-graph blast radius — how many other functions transitively call each
changed function. Helps code reviewers focus on highest-impact changes.

Usage:
    python blast_radius.py [--repo PATH] [--base BRANCH] [--head BRANCH] [--top N]
    python blast_radius.py --diff mychanges.diff   # from a saved diff file
    python blast_radius.py --file module.py --functions func1,func2  # ad-hoc

No external dependencies — pure Python stdlib + git CLI.
"""

import ast
import argparse
import collections
import os
import re
import subprocess
import sys
import textwrap
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple


# ── Call-graph builder ────────────────────────────────────────────────────────

class CallGraphBuilder(ast.NodeVisitor):
    """
    Walks a Python AST and builds:
      callers[func] = set of functions that func calls
      callees[func] = set of functions that call func  (reverse map)
    """

    def __init__(self):
        self.callers: Dict[str, Set[str]] = collections.defaultdict(set)
        self._scope_stack: List[str] = []

    def _current_scope(self) -> Optional[str]:
        return self._scope_stack[-1] if self._scope_stack else None

    def visit_FunctionDef(self, node: ast.FunctionDef):
        self.callers.setdefault(node.name, set())
        self._scope_stack.append(node.name)
        self.generic_visit(node)
        self._scope_stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node: ast.Call):
        scope = self._current_scope()
        if scope is None:
            self.generic_visit(node)
            return

        callee = None
        if isinstance(node.func, ast.Name):
            callee = node.func.id
        elif isinstance(node.func, ast.Attribute):
            callee = node.func.attr

        if callee:
            self.callers[scope].add(callee)

        self.generic_visit(node)

    def reverse_map(self) -> Dict[str, Set[str]]:
        """Return callees[callee] = set of callers."""
        rev: Dict[str, Set[str]] = collections.defaultdict(set)
        for caller, callees in self.callers.items():
            for callee in callees:
                rev[callee].add(caller)
        return rev


def build_call_graph(source: str) -> Tuple[Dict[str, Set[str]], Dict[str, Set[str]]]:
    """Parse source, return (callers, reverse_callers)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}, {}
    builder = CallGraphBuilder()
    builder.visit(tree)
    return dict(builder.callers), builder.reverse_map()


def transitive_callers(func: str, reverse_map: Dict[str, Set[str]]) -> Set[str]:
    """BFS: find all functions that (transitively) call `func`."""
    visited: Set[str] = set()
    queue = collections.deque([func])
    while queue:
        current = queue.popleft()
        for caller in reverse_map.get(current, set()):
            if caller not in visited:
                visited.add(caller)
                queue.append(caller)
    return visited


# ── Diff parser ───────────────────────────────────────────────────────────────

def get_diff(repo_path: str, base: str, head: str) -> str:
    result = subprocess.run(
        ["git", "diff", f"{base}...{head}", "--", "*.py"],
        cwd=repo_path,
        capture_output=True,
        text=True,
    )
    return result.stdout


def parse_diff_for_changed_functions(diff: str, repo_path: str = ".") -> Dict[str, List[str]]:
    """
    Parse unified diff → {filepath: [changed_function_names]}.
    Heuristic: track which function each changed line falls inside.
    """
    changed: Dict[str, List[str]] = collections.defaultdict(list)
    current_file = None
    current_source = None
    func_ranges: List[Tuple[int, int, str]] = []  # (start, end, name)

    def _parse_function_ranges(source: str) -> List[Tuple[int, int, str]]:
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return []
        ranges = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                end = getattr(node, 'end_lineno', node.lineno + 50)
                ranges.append((node.lineno, end, node.name))
        return sorted(ranges)

    def _func_at_line(lineno: int, ranges: List[Tuple[int, int, str]]) -> Optional[str]:
        for start, end, name in ranges:
            if start <= lineno <= end:
                return name
        return None

    file_pattern = re.compile(r'^\+\+\+ b/(.+\.py)$')
    hunk_pattern = re.compile(r'^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@')
    current_new_line = 0

    for line in diff.splitlines():
        m_file = file_pattern.match(line)
        if m_file:
            current_file = m_file.group(1)
            fpath = os.path.join(repo_path, current_file)
            if os.path.exists(fpath):
                with open(fpath) as f:
                    current_source = f.read()
                func_ranges = _parse_function_ranges(current_source)
            else:
                current_source = None
                func_ranges = []
            continue

        m_hunk = hunk_pattern.match(line)
        if m_hunk:
            current_new_line = int(m_hunk.group(1))
            continue

        if line.startswith('+') and not line.startswith('+++'):
            if current_file and func_ranges:
                fname = _func_at_line(current_new_line, func_ranges)
                if fname and fname not in changed[current_file]:
                    changed[current_file].append(fname)
            current_new_line += 1
        elif line.startswith('-') and not line.startswith('---'):
            pass  # removed lines don't advance new-file line counter
        else:
            current_new_line += 1

    return dict(changed)


# ── Blast radius scorer ───────────────────────────────────────────────────────

@dataclass
class FunctionImpact:
    name: str
    file: str
    direct_callees: int       # functions this one calls
    transitive_callers: int   # functions that call this one (transitively)
    blast_radius: int         # transitive_callers = the "risk surface"
    callers_list: List[str] = field(default_factory=list)


def score_blast_radius(
    changed_funcs: Dict[str, List[str]],
    repo_path: str = ".",
) -> List[FunctionImpact]:
    """
    For each changed function, compute blast radius across all Python files.
    """
    # Build a unified call graph from all Python files in the repo
    unified_reverse: Dict[str, Set[str]] = collections.defaultdict(set)

    py_files = []
    for root, dirs, files in os.walk(repo_path):
        dirs[:] = [d for d in dirs if d not in {'.git', '__pycache__', 'node_modules', '.venv', 'venv'}]
        for f in files:
            if f.endswith('.py'):
                py_files.append(os.path.join(root, f))

    for pyfile in py_files:
        try:
            with open(pyfile) as f:
                source = f.read()
        except Exception:
            continue
        _, rev = build_call_graph(source)
        for callee, callers in rev.items():
            unified_reverse[callee].update(callers)

    impacts = []
    for filepath, funcs in changed_funcs.items():
        full_path = os.path.join(repo_path, filepath)
        try:
            with open(full_path) as f:
                src = f.read()
            callers_map, _ = build_call_graph(src)
        except Exception:
            callers_map = {}

        for func in funcs:
            tc = transitive_callers(func, unified_reverse)
            direct = len(callers_map.get(func, set()))
            impact = FunctionImpact(
                name=func,
                file=filepath,
                direct_callees=direct,
                transitive_callers=len(tc),
                blast_radius=len(tc),
                callers_list=sorted(tc)[:10],  # show top 10
            )
            impacts.append(impact)

    return sorted(impacts, key=lambda x: x.blast_radius, reverse=True)


# ── Report printer ────────────────────────────────────────────────────────────

def print_blast_report(impacts: List[FunctionImpact], top_n: int = 10):
    if not impacts:
        print("  No changed functions found in diff.")
        return

    print()
    print("=" * 65)
    print("  PR Blast Radius Report — Review these first!")
    print("=" * 65)
    print(f"  {'Rank':<5} {'Function':<30} {'Blast Radius':>12}  File")
    print(f"  {'-'*4} {'-'*30} {'-'*12}  {'-'*20}")

    for i, impact in enumerate(impacts[:top_n], 1):
        shortfile = impact.file.replace('\\', '/').split('/')[-1]
        print(f"  #{i:<4} {impact.name:<30} {impact.blast_radius:>8} callers  {shortfile}")
        if impact.callers_list:
            callers_preview = ', '.join(impact.callers_list[:5])
            if len(impact.callers_list) > 5:
                callers_preview += f' (+{len(impact.callers_list)-5} more)'
            print(f"         └─ called by: {callers_preview}")

    total = len(impacts)
    total_surface = sum(i.blast_radius for i in impacts)
    print()
    print(f"  Changed functions: {total} | Total blast surface: {total_surface} transitive callers")
    print("=" * 65)
    print()

    if impacts[0].blast_radius > 5:
        top = impacts[0]
        print(f"  ⚠  Highest risk: {top.name}() touches {top.blast_radius} transitive callers.")
        print(f"     Review {top.file} carefully.")
    print()


# ── CLI ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="pr-blast-radius: rank changed functions by call-graph impact",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent("""
          Examples:
            # Compare feature branch to main
            python blast_radius.py --repo . --base main --head feature/my-pr

            # From a saved diff file
            python blast_radius.py --diff changes.diff --repo .

            # Ad-hoc: specify file and functions directly
            python blast_radius.py --file mymodule.py --functions parse,validate,save
        """),
    )
    parser.add_argument("--repo", default=".", help="Path to git repo (default: .)")
    parser.add_argument("--base", default="HEAD~1", help="Base branch/commit (default: HEAD~1)")
    parser.add_argument("--head", default="HEAD", help="Head branch/commit (default: HEAD)")
    parser.add_argument("--diff", help="Use a saved unified diff file instead of running git")
    parser.add_argument("--file", help="Ad-hoc: Python file to analyze")
    parser.add_argument("--functions", help="Ad-hoc: comma-separated function names (requires --file)")
    parser.add_argument("--top", type=int, default=10, help="Show top N results (default: 10)")
    args = parser.parse_args()

    print("\npr-blast-radius: computing call-graph impact of changed functions")

    if args.file and args.functions:
        # Ad-hoc mode
        changed_funcs = {args.file: args.functions.split(',')}
    elif args.diff:
        with open(args.diff) as f:
            diff = f.read()
        changed_funcs = parse_diff_for_changed_functions(diff, repo_path=args.repo)
    else:
        print(f"  Computing diff: {args.base}...{args.head}")
        diff = get_diff(args.repo, args.base, args.head)
        if not diff:
            print("  No Python changes found in diff.")
            sys.exit(0)
        changed_funcs = parse_diff_for_changed_functions(diff, repo_path=args.repo)

    if not changed_funcs:
        print("  No changed functions detected.")
        sys.exit(0)

    total_changed = sum(len(v) for v in changed_funcs.values())
    print(f"  Found {total_changed} changed function(s) across {len(changed_funcs)} file(s)")
    print(f"  Building call graph from repo: {os.path.abspath(args.repo)}")

    impacts = score_blast_radius(changed_funcs, repo_path=args.repo)
    print_blast_report(impacts, top_n=args.top)


if __name__ == "__main__":
    main()
