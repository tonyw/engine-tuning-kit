#!/usr/bin/env python3
import html
import json
from collections import defaultdict
from pathlib import Path

from e2e import load_manifest, load_records, read_json, stats


def number(value, digits=1):
    return "not-collected" if value is None else f"{value:.{digits}f}"


def output_dir_for(manifest_path, manifest):
    output_dir = Path(manifest.get("output_dir", manifest_path.parent))
    if not output_dir.is_absolute():
        output_dir = (manifest_path.parent / output_dir).resolve()
    return output_dir


def report_rows(records):
    grouped = defaultdict(list)
    for record in records:
        if record["role"] == "measurement":
            grouped[(record["arm_id"], record["prompt_id"])].append(record)
    rows = []
    for (arm_id, prompt_id), items in sorted(grouped.items()):
        drafted = sum(item.get("draft_tokens") or 0 for item in items)
        accepted = sum(item.get("draft_accepted") or 0 for item in items)
        rows.append({
            "arm_id": arm_id,
            "prompt_id": prompt_id,
            "n": len(items),
            "ttft": stats([item.get("ttft_ms") for item in items])["median"],
            "prefill": stats([item.get("prefill_tps") for item in items])["median"],
            "decode": stats([item.get("decode_tps") for item in items])["median"],
            "elapsed": stats([item.get("elapsed_ms") for item in items])["median"],
            "acceptance": 100 * accepted / drafted if drafted else None,
            "quality": all(item.get("quality_passed") is not False for item in items),
        })
    return rows


def chart_svg(rows):
    width = 1000
    left = 190
    row_height = 42
    height = 110 + row_height * len(rows)
    maximum = max([row["decode"] or 0 for row in rows] + [1])
    scale = (width - left - 90) / maximum
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#f7f9fc"/>',
        '<text x="24" y="38" font-family="sans-serif" font-size="22" font-weight="bold" fill="#17324d">Decode throughput (tok/s, median)</text>',
        '<text x="24" y="66" font-family="sans-serif" font-size="13" fill="#64748b">Generated from runs.jsonl; cold and warmup requests are excluded.</text>',
    ]
    colors = ["#2878b5", "#3a9d6e", "#e8923a", "#7561a8"]
    for index, row in enumerate(rows):
        y = 92 + index * row_height
        value = row["decode"] or 0
        bar_width = value * scale
        color = colors[index % len(colors)]
        label = html.escape(f"{row['arm_id']} / {row['prompt_id']}")
        parts.append(f'<text x="{left - 12}" y="{y + 19}" text-anchor="end" font-family="sans-serif" font-size="14" fill="#243447">{label}</text>')
        parts.append(f'<rect x="{left}" y="{y}" width="{bar_width:.2f}" height="26" rx="4" fill="{color}"/>')
        parts.append(f'<text x="{left + bar_width + 8:.2f}" y="{y + 19}" font-family="sans-serif" font-size="14" fill="#17324d">{value:.1f}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def markdown_report(manifest, summary, rows, decision):
    scenario = summary["scenario"]
    lines = [
        f"# Experiment: {manifest['experiment_id']}",
        "",
        manifest["hypothesis"],
        "",
        "## Protocol",
        "",
        f"- Comparison type: `{summary['comparison_type']}`",
        f"- Quality status: `{summary['quality']['status']}`",
        f"- Screen stage / metric: `{summary['stage']}` / `{summary['metric']}`",
        f"- Noise: `{summary['noise'] or 'within threshold'}`",
        f"- Context capacity: {scenario['context_capacity']} tokens",
        f"- Declared prompt tokens: {scenario['prompt_tokens']}",
        f"- Concurrency: {scenario['concurrency']}",
        f"- Cache state: `{scenario['cache_state']}`",
        "",
        "Allocated context capacity and actual prompt length are separate fields. Historical and combined-recipe comparisons are not single-factor ablations.",
        "",
        "## Results",
        "",
        "| Arm | Prompt | n | TTFT ms | Prefill tok/s | Decode tok/s | Elapsed ms | Draft acceptance | Quality |",
        "|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for row in rows:
        acceptance = "not-collected" if row["acceptance"] is None else f"{row['acceptance']:.1f}%"
        lines.append(f"| {row['arm_id']} | {row['prompt_id']} | {row['n']} | {number(row['ttft'])} | {number(row['prefill'])} | {number(row['decode'])} | {number(row['elapsed'])} | {acceptance} | {'pass' if row['quality'] else 'fail'} |")
    lines.extend(["", "![Decode throughput](report.svg)", "", "## Comparisons", ""])
    if not summary["comparisons"]:
        lines.append("Single-arm summary; no baseline/candidate verdict is available.")
    for name, comparison in summary["comparisons"].items():
        lines.extend([
            f"### {name}",
            "",
            f"- Verdict: **{comparison['verdict']}**",
            f"- Improvement: {number(comparison['improvement_pct'], 2)}%",
            f"- Robust wins: {comparison['robust_wins']}",
            f"- Pair sign fraction: {number(comparison['sign_fraction'], 3)}",
            f"- Quality: {'pass' if comparison['quality_passed'] else 'fail'}",
            "",
        ])
    if decision:
        lines.extend(["## Gate", "", f"- {decision['gate']}: **{decision['status']}**"])
        for reason in decision.get("reasons", []):
            lines.append(f"- {reason}")
    return "\n".join(lines) + "\n"


def html_report(manifest, summary, rows, decision, svg):
    table_rows = []
    for row in rows:
        acceptance = "not-collected" if row["acceptance"] is None else f"{row['acceptance']:.1f}%"
        table_rows.append("<tr>" + "".join([
            f"<td>{html.escape(row['arm_id'])}</td>", f"<td>{html.escape(row['prompt_id'])}</td>", f"<td>{row['n']}</td>",
            f"<td>{number(row['ttft'])}</td>", f"<td>{number(row['prefill'])}</td>", f"<td>{number(row['decode'])}</td>",
            f"<td>{number(row['elapsed'])}</td>", f"<td>{acceptance}</td>", f"<td>{'pass' if row['quality'] else 'fail'}</td>",
        ]) + "</tr>")
    comparisons = []
    for name, comparison in summary["comparisons"].items():
        comparisons.append(f"<section><h3>{html.escape(name)}</h3><p>Verdict: <strong>{comparison['verdict']}</strong>; improvement: {number(comparison['improvement_pct'], 2)}%; robust wins: {comparison['robust_wins']}; pair sign fraction: {number(comparison['sign_fraction'], 3)}.</p></section>")
    decision_html = "" if not decision else f"<h2>Gate</h2><p>{html.escape(decision['gate'])}: <strong>{decision['status']}</strong></p>" + "".join(f"<p>{html.escape(reason)}</p>" for reason in decision.get("reasons", []))
    scenario = summary["scenario"]
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(manifest['experiment_id'])}</title>
<style>body{{margin:0;background:#eef2f7;color:#243447;font:15px/1.65 sans-serif}}main{{max-width:1180px;margin:28px auto;padding:40px;background:white;border-radius:12px}}table{{border-collapse:collapse;width:100%}}th,td{{border:1px solid #d7e0e8;padding:8px;text-align:left}}th{{background:#eaf2f8}}svg{{max-width:100%;height:auto}}code{{background:#eef2f7;padding:2px 4px}}</style></head><body><main>
<h1>Experiment: {html.escape(manifest['experiment_id'])}</h1><p>{html.escape(manifest['hypothesis'])}</p>
<h2>Protocol</h2><p>Comparison: <code>{summary['comparison_type']}</code>; quality: <code>{summary['quality']['status']}</code>; stage: {summary['stage']}; noise: {summary['noise'] or 'within threshold'}.</p>
<p>Context capacity: {scenario['context_capacity']}; declared prompt tokens: {scenario['prompt_tokens']}; concurrency: {scenario['concurrency']}; cache: {scenario['cache_state']}.</p>
<h2>Results</h2><table><thead><tr><th>Arm</th><th>Prompt</th><th>n</th><th>TTFT ms</th><th>Prefill tok/s</th><th>Decode tok/s</th><th>Elapsed ms</th><th>Draft acceptance</th><th>Quality</th></tr></thead><tbody>{''.join(table_rows)}</tbody></table>
{svg}<h2>Comparisons</h2>{''.join(comparisons) or '<p>Single-arm summary; no comparison verdict.</p>'}{decision_html}</main></body></html>"""


def generate_report(manifest_path, write_html=False):
    manifest_path = Path(manifest_path).resolve()
    manifest = load_manifest(manifest_path)
    output_dir = output_dir_for(manifest_path, manifest)
    summary = read_json(output_dir / "summary.json")
    records = load_records(output_dir / "runs.jsonl")
    decision = read_json(output_dir / "decision.json") if (output_dir / "decision.json").exists() else None
    rows = report_rows(records)
    svg = chart_svg(rows)
    (output_dir / "report.svg").write_text(svg, encoding="utf-8")
    report_path = output_dir / "report.md"
    report_path.write_text(markdown_report(manifest, summary, rows, decision), encoding="utf-8")
    if write_html:
        (output_dir / "report.html").write_text(html_report(manifest, summary, rows, decision, svg), encoding="utf-8")
    return report_path
