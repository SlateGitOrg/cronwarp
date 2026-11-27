"""Text, JSON and Markdown renderers."""

from __future__ import annotations

import json
from collections import Counter

from cronwarp.findings import DESCRIPTION, KINDS, Finding
from cronwarp.stagger import StaggerReport
from cronwarp.verify import VerifyResult

EXPLAIN_KINDS = ("DOM_DOW_OR", "NEVER_FIRES", "OVERLAP", "HERD")


def _group(findings: list[Finding]) -> dict[str, list[Finding]]:
    return {kind: [f for f in findings if f.kind == kind] for kind in KINDS if any(
        f.kind == kind for f in findings
    )}  # fmt: skip


def audit_text(findings: list[Finding], meta: dict) -> str:
    lines = [
        f"cronwarp audit  {meta['from']} .. {meta['to']}  semantics={meta['semantics']}  "
        f"tz-default={meta['tz_default']}",
        f"{meta['jobs']} entries ({meta['scheduled']} scheduled, {meta['reboot']} @reboot) "
        f"on {len(meta['hosts'])} hosts, {len(findings)} findings",
    ]
    for kind, items in _group(findings).items():
        lines.append("")
        lines.append(f"{kind}  {items[0].severity}  ({len(items)})  {DESCRIPTION[kind]}")
        loc_w = max(len(f.location) for f in items)
        sched_w = max(len(f.schedule) for f in items)
        tz_w = max(len(f.tz) for f in items)
        for f in items:
            shown = " | ".join(f.examples[:2])
            suffix = f"  e.g. {shown}" if shown else ""
            lines.append(
                f"  {f.location:<{loc_w}}  {f.schedule:<{sched_w}}  {f.tz:<{tz_w}}{suffix}"
            )
            if kind in EXPLAIN_KINDS:
                lines.append(f"      {f.message}")
            if f.members:
                shown_members = ", ".join(m.split(":", 1)[1] for m in f.members[:4])
                lines.append(f"      members: {shown_members}, ... ({len(f.members)} jobs)")
    counts = Counter(f.kind for f in findings)
    lines.append("")
    lines.append(
        "summary: " + (", ".join(f"{k}={counts[k]}" for k in KINDS if counts[k]) or "clean")
    )
    for error in meta.get("errors", []):
        lines.append(f"parse error: {error}")
    return "\n".join(lines)


def audit_json(findings: list[Finding], meta: dict) -> str:
    counts = Counter(f.kind for f in findings)
    payload = {
        "window": {"from": meta["from"], "to": meta["to"]},
        "semantics": meta["semantics"],
        "tz_default": meta["tz_default"],
        "jobs": meta["jobs"],
        "summary": {kind: counts[kind] for kind in KINDS if counts[kind]},
        "findings": [f.to_dict() for f in findings],
        "parse_errors": meta.get("errors", []),
    }
    return json.dumps(payload, indent=2)


def audit_markdown(findings: list[Finding], meta: dict) -> str:
    lines = [
        "# cronwarp audit",
        "",
        f"Window {meta['from']} to {meta['to']}, semantics `{meta['semantics']}`, "
        f"default zone `{meta['tz_default']}`, {meta['jobs']} entries, {len(findings)} findings.",
    ]
    for kind, items in _group(findings).items():
        lines += ["", f"## {kind} ({len(items)}, {items[0].severity})", "", DESCRIPTION[kind], ""]
        lines += ["| Location | Schedule | Zone | Examples (UTC) |", "| --- | --- | --- | --- |"]
        for f in items:
            lines.append(
                f"| `{f.location}` | `{f.schedule}` | {f.tz} | {'; '.join(f.examples[:2])} |"
            )
    return "\n".join(lines)


def render_audit(findings: list[Finding], meta: dict, fmt: str) -> str:
    return {"table": audit_text, "json": audit_json, "md": audit_markdown}[fmt](findings, meta)


def stagger_text(report: StaggerReport, meta: dict) -> str:
    lines = [
        f"cronwarp stagger  window=+/-{report.window} min  {meta['from']} .. {meta['to']}  "
        f"semantics={meta['semantics']}",
        f"busiest start minute   {report.before.busiest_start_minute} -> "
        f"{report.after.busiest_start_minute} starts",
        f"peak running jobs      {report.before.peak_concurrency} -> "
        f"{report.after.peak_concurrency}",
        f"moved {len(report.proposals)} jobs; {len(report.unmovable)} staggerable jobs "
        "could not be moved",
    ]
    if report.proposals:
        width = max(len(p.job_id) for p in report.proposals)
        sched = max(len(p.old_schedule) for p in report.proposals)
        for p in report.proposals:
            lines.append(
                f"  {p.job_id:<{width}}  {p.old_schedule:<{sched}}  ->  {p.new_schedule:<{sched}}"
                f"  ({p.offset:+d} min)"
            )
    for job, reason in report.unmovable:
        lines.append(f"  unmoved {job}: {reason}")
    return "\n".join(lines)


def stagger_json(report: StaggerReport, meta: dict) -> str:
    payload = {"window": {"from": meta["from"], "to": meta["to"]}, "semantics": meta["semantics"]}
    payload.update(report.to_dict())
    return json.dumps(payload, indent=2)


def verify_text(results: list[VerifyResult]) -> str:
    bad = [r for r in results if not r.ok]
    jobs = len({r.job_id for r in results})
    sems = sorted({r.semantics for r in results})
    lines = [
        f"cronwarp verify  {jobs} jobs x {len(sems)} semantics ({', '.join(sems)}), "
        f"{sum(r.windows for r in results)} window checks, "
        f"{sum(r.firings for r in results)} firings compared",
    ]
    if not bad:
        lines.append("engine and oracle agree on every firing")
    for r in bad:
        lines.append(f"MISMATCH {r.job_id} [{r.semantics}] e.g. {', '.join(r.mismatches[:3])}")
    return "\n".join(lines)
