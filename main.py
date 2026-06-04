"""
main.py — Entry point for the Company One-Pager Generator.

Usage:
    python main.py "Bharat Forge Limited"
    python main.py "Bharat Forge Limited" --ticker BHARATFORG --url https://www.bharatforge.com
    python main.py "Brakes India Private Limited" --url https://www.brakesindia.com

This runs Stage 0 (disambiguation) and Stage 1 (data collection).
Output is saved to outputs/<company_slug>/raw_data.json
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path
from datetime import datetime
from src.utils.dedup import deduplicate_claims

# ── Fix Python path so 'src' is always findable regardless of how/where ──
# This makes `from src.orchestrator import ...` work even if the user runs
# the script from a different working directory or via VS Code's run button.
_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# Also ensure __init__.py files exist (in case they were lost during download)
for _pkg in [_ROOT / "src", _ROOT / "src" / "agents", _ROOT / "src" / "utils"]:
    _pkg.mkdir(parents=True, exist_ok=True)
    _init = _pkg / "__init__.py"
    if not _init.exists():
        _init.write_text("# auto-created by main.py\n")

from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TimeElapsedColumn
from rich.table import Table
from rich import print as rprint

load_dotenv()
console = Console()

# ------------------------------------------------------------------ #
# Validate environment before importing heavy modules                  #
# ------------------------------------------------------------------ #

def check_env():
    api_key = os.environ.get("GROQ_API_KEY", "")

    if not api_key or not api_key.startswith("gsk_"):
        console.print(
            Panel(
                "[bold red]GROQ_API_KEY not set or invalid.[/bold red]\n\n"
                "1. Go to https://console.groq.com/keys\n"
                "2. Create a free API key\n"
                "3. Create a [bold].env[/bold] file in this folder:\n"
                "   [dim]GROQ_API_KEY=gsk_xxxxxxxxxxxxxxxxx[/dim]",
                title="Setup Required",
                border_style="red",
            )
        )
        sys.exit(1)


# ------------------------------------------------------------------ #
# Output helpers                                                       #
# ------------------------------------------------------------------ #

def slugify(name: str) -> str:
    """Convert company name to safe folder name."""
    import re
    return re.sub(r"[^\w\-]", "_", name).strip("_")[:50]


def save_outputs(company_slug: str, profile_dict: dict, all_claims: list) -> Path:
    """Save raw data to outputs/<slug>/raw_data.json"""
    out_dir = Path("outputs") / company_slug
    out_dir.mkdir(parents=True, exist_ok=True)

    raw_data = {
        "generated_at": datetime.now().isoformat(),
        "company_profile": profile_dict,
        "claims": {
            "total": len(all_claims),
            "verified": len([c for c in all_claims if c.get("confidence") != "NOT_FOUND"]),
            "not_found": len([c for c in all_claims if c.get("confidence") == "NOT_FOUND"]),
            "items": all_claims,
        }
    }

    out_file = out_dir / "raw_data.json"
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(raw_data, f, indent=2, ensure_ascii=False)

    return out_file


def print_summary(profile, all_claims: list):
    """Print a Rich summary table of collected claims."""
    console.print()
    console.print(Panel(
        f"[bold green]{profile.canonical_name}[/bold green]\n"
        f"[dim]{profile.sector} | {'Listed: ' + profile.ticker if profile.is_listed else 'Unlisted'}[/dim]\n"
        f"[dim]{profile.website or 'No website'}[/dim]",
        title="Company Profile",
        border_style="green",
    ))

    # Claims breakdown table
    table = Table(title="Collected Claims", show_header=True, header_style="bold cyan")
    table.add_column("Agent", style="dim", width=16)
    table.add_column("HIGH", justify="right", style="green")
    table.add_column("MEDIUM", justify="right", style="yellow")
    table.add_column("LOW", justify="right", style="dim")
    table.add_column("NOT FOUND", justify="right", style="red")
    table.add_column("Total", justify="right", style="bold")

    agent_prefixes = {
        "Web researcher":   lambda c: c["field_name"].startswith(("overview_", "client_search")),
        "Financial agent":  lambda c: c["field_name"].startswith(("revenue_", "ebitda_", "net_", "market_", "financial_", "opm_", "eps_", "industry_")),
        "Product agent":    lambda c: c["field_name"].startswith(("product_", "client_")),
        "MCA agent":        lambda c: c["field_name"].startswith(("cin", "incorporation_", "authorized_", "paid_up_", "registered_", "director_", "mca_")),
    }

    total_by_conf = {"HIGH": 0, "MEDIUM": 0, "LOW": 0, "NOT_FOUND": 0}

    for agent_name, matcher in agent_prefixes.items():
        agent_claims = [c for c in all_claims if matcher(c)]
        by_conf = {k: 0 for k in ["HIGH", "MEDIUM", "LOW", "NOT_FOUND"]}
        for c in agent_claims:
            conf = c.get("confidence", "LOW")
            by_conf[conf] = by_conf.get(conf, 0) + 1
            total_by_conf[conf] = total_by_conf.get(conf, 0) + 1

        table.add_row(
            agent_name,
            str(by_conf["HIGH"]),
            str(by_conf["MEDIUM"]),
            str(by_conf["LOW"]),
            str(by_conf["NOT_FOUND"]),
            str(len(agent_claims)),
        )

    table.add_section()
    table.add_row(
        "[bold]TOTAL[/bold]",
        f"[bold green]{total_by_conf['HIGH']}[/bold green]",
        f"[bold yellow]{total_by_conf['MEDIUM']}[/bold yellow]",
        f"[bold]{total_by_conf['LOW']}[/bold]",
        f"[bold red]{total_by_conf['NOT_FOUND']}[/bold red]",
        f"[bold]{len(all_claims)}[/bold]",
    )
    console.print(table)


# ------------------------------------------------------------------ #
# Main pipeline runner                                                 #
# ------------------------------------------------------------------ #

def run_pipeline(company_name: str, ticker: str = None, url: str = None):
    from src.orchestrator import disambiguate
    from src.agents import web_researcher, financial_agent, product_agent, mca_agent, annual_report_agent

    start_time = time.time()

    console.print()
    console.print(Panel(
        f"[bold]Generating one-pager for:[/bold] [cyan]{company_name}[/cyan]",
        title="Company One-Pager Generator",
        border_style="cyan",
    ))

    # ── Stage 0: Disambiguation ───────────────────────────────────
    console.print("\n[bold cyan]Stage 0[/bold cyan] — Identifying company entity...")
    profile = disambiguate(company_name, ticker=ticker, url=url)
    console.print(f"  [OK] Resolved: [green]{profile.canonical_name}[/green]")
    if profile.is_listed:
        console.print(f"  [OK] Listed on {profile.exchange}: [green]{profile.ticker}[/green]")
    else:
        console.print(f"  ℹ [yellow]Unlisted company[/yellow] — will use alternative sources")

    # ── Stage 1: Parallel data collection ────────────────────────
    console.print("\n[bold cyan]Stage 1[/bold cyan] — Collecting data from all sources...")
    all_claims = []

    from concurrent.futures import ThreadPoolExecutor, as_completed

    agents = [
        ("1A Web researcher",      web_researcher,      profile.run_web_research),
        ("1B Financial agent",     financial_agent,     True),
        ("1C Product agent",       product_agent,       profile.run_product_scrape),
        ("1D MCA agent",           mca_agent,           profile.run_financial_mca),
        ("1E Annual Report agent", annual_report_agent, profile.run_annual_report),
    ]

    def _run_agent(label, module, should_run):
        if not should_run:
            return label, [], "skipped"
        try:
            result = module.run(profile)
            return label, result, "ok"
        except Exception as e:
            return label, [], f"FAILED: {e}"

    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {
            pool.submit(_run_agent, label, mod, flag): label
            for label, mod, flag in agents
        }
        agent_results = {}
        for future in as_completed(futures):
            label, claims_out, status = future.result()
            agent_results[label] = (claims_out, status)

    # Print results in original order and collect claims
    for label, mod, flag in agents:
        claims_out, status = agent_results[label]
        if status == "skipped":
            console.print(f"  [dim]↷ {label} skipped[/dim]")
        elif status == "ok":
            verified = len([c for c in claims_out if c.is_verified()])
            not_found = len([c for c in claims_out if not c.is_verified()])
            console.print(
                f"  ✓ {label}: [green]{verified} claims[/green] "
                f"[dim]/ {not_found} not found[/dim]"
            )
            all_claims.extend(claims_out)
        else:
            console.print(f"  [red]✗ {label}: {status}[/red]")
        # ── Deduplicate claims ────────────────────────────────────────

    before = len(all_claims)

    all_claims = deduplicate_claims(all_claims)

    after = len(all_claims)

    console.print(
        f"\n[cyan]Deduplication:[/cyan] "
        f"{before} → {after} claims"
    )

    # ── Rank claims by source quality ─────────────────────────────

    all_claims.sort(
        key=lambda c: (
            c.source_score(),
            len(c.raw_text or "")
        ),
        reverse=True
    )

    # ── Save outputs (Raw Data) ───────────────────────────────────

    slug = slugify(profile.canonical_name)
    out_dir = Path("outputs") / slug

    claims_dicts = [c.to_dict() for c in all_claims]

    out_file = save_outputs(
        slug,
        profile.to_dict(),
        claims_dicts
    )

    # ── Stage 2: Citation Engine ──────────────────────────────────
    console.print("\n[bold cyan]Stage 2[/bold cyan] — Verifying claims with Citation Engine...")
    from src.citation_engine import verify_claims
    verified_claims = verify_claims(all_claims)
    
    # ── Stage 3: Synthesis & Writer ───────────────────────────────
    console.print("\n[bold cyan]Stage 3[/bold cyan] — Generating One-Pager...")
    from src.writer import generate_one_pager
    one_pager_md = generate_one_pager(profile, verified_claims)
    
    # ── Stage 4: Renderer ─────────────────────────────────────────
    console.print("\n[bold cyan]Stage 4[/bold cyan] — Rendering output...")
    from src.renderer import save_markdown, save_pptx
    md_file = save_markdown(one_pager_md, out_dir)
    pptx_file = save_pptx(one_pager_md, profile, out_dir)

    # ── Print summary ─────────────────────────────────────────────
    # Re-print summary with final verified claims
    print_summary(profile, [c.to_dict() for c in verified_claims])

    elapsed = round(time.time() - start_time, 1)
    console.print(f"\n[bold green][OK] Pipeline completed in {elapsed}s[/bold green]")
    console.print(f"  Raw data saved to: [cyan]{out_file}[/cyan]")
    console.print(f"  One-Pager (Markdown) saved to: [bold cyan]{md_file}[/bold cyan]")
    if pptx_file:
        console.print(f"  One-Pager (PPTX) saved to: [bold cyan]{pptx_file}[/bold cyan]\n")
    else:
        console.print("\n")

    return profile, verified_claims


# ------------------------------------------------------------------ #
# CLI                                                                  #
# ------------------------------------------------------------------ #

def main():
    parser = argparse.ArgumentParser(
        description="Generate a sourced company one-pager from just a company name.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py "Bharat Forge Limited"
  python main.py "Bharat Forge Limited" --ticker BHARATFORG --url https://www.bharatforge.com
  python main.py "Brakes India Private Limited" --url https://www.brakesindia.com
        """,
    )
    parser.add_argument("company_name", help="Company name to research")
    parser.add_argument("--ticker", default=None, help="Stock ticker (e.g. BHARATFORG)")
    parser.add_argument("--url", default=None, help="Company website URL")

    args = parser.parse_args()

    check_env()

    try:
        run_pipeline(
            company_name=args.company_name,
            ticker=args.ticker,
            url=args.url,
        )
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted by user.[/yellow]")
        sys.exit(0)
    except Exception as e:
        console.print(f"\n[bold red]Fatal error:[/bold red] {e}")
        console.print_exception()
        sys.exit(1)


if __name__ == "__main__":
    main()