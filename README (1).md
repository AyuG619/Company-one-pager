# Company One-Pager Generator

An AI pipeline that produces a sourced, citation-tagged company one-pager — overview, financials, products, clients — from just a company name. Built for the kind of briefing an investment banker or PE analyst hands to a deal team.

Every claim carries a citation and a confidence score. If something cannot be verified against a real source, it does not appear.

---

## What it produces

| Section | Content |
|---|---|
| **Company Overview** | What the business does, end-markets, scale, strategy — every line traced to a source |
| **Financial Snapshot** | Multi-year table: Revenue, Growth %, EBITDA, Net Profit, OPM%, EPS — built deterministically, never hallucinated |
| **Products & Clients** | Named product lines and customers with logos where sources support them |
| **Citations** | Every claim tagged with exact source and confidence score (HIGH / MEDIUM / LOW) |

Output formats: `one_pager.pptx` · `one_pager.md` · `raw_data.json`

---

## Quickstart

### Prerequisites

- Python 3.10+
- [Groq API key](https://console.groq.com/keys) — free tier
- [Google Gemini API key](https://aistudio.google.com/apikey) — free tier

### 1. Clone

```bash
git clone https://github.com/<your-username>/company-one-pager.git
cd company-one-pager
```

### 2. Create virtual environment

```bash
python -m venv venv

# Windows
venv\Scripts\activate

# Mac / Linux
source venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Set API keys

Create a `.env` file in the project root:

```env
GROQ_API_KEY=gsk_xxxxxxxxxxxxxxxxxxxxxxxxx
GEMINI_API_KEY=AIzaxxxxxxxxxxxxxxxxxxxxxxxxx
```

### 5. Run

```bash
# Minimal — just a name
python main.py "Bharat Forge Limited"

# With hints — significantly improves accuracy
python main.py "Bharat Forge Limited" --ticker BHARATFORG --url https://www.bharatforge.com

# Unlisted company
python main.py "Brakes India Private Limited" --url https://www.brakesindia.com
```

Results are saved to `outputs/<CompanyName>/`.

---

## Pipeline

```
Input: company name (+ optional ticker / URL)
         │
         ▼
  Stage 0 · Orchestrator  [Groq llama-3.3-70b]
  ──────────────────────────────────────────────
  Resolves canonical name, ticker, sector, website
  via DuckDuckGo search + LLM disambiguation.
  Sets agent routing flags.
         │
         ▼
  Stage 1 · Parallel data collection  [5 agents]
  ──────────────────────────────────────────────
  1A  Web researcher     company website · Wikipedia · DuckDuckGo
  1B  Financial agent    Screener.in · yfinance · financial news
  1C  Product agent      website scrape · OEM mention search
  1D  MCA agent          Zauba Corp / IndiaFilings (MCA21 proxy)
  1E  Annual report      IR page → PDF download → PyMuPDF extract
         │
         ▼
  Deduplication + source ranking
         │
         ▼
  Stage 2 · Citation Engine  [Groq llama-3.1-8b-instant]
  ──────────────────────────────────────────────
  Trusted sources (Screener, official site,
  annual report, NSE/BSE/MCA) → bypass LLM.

  All other claims → LLM verifies each claim
  against actual source text (400 char window,
  batches of 4 to stay within 6K TPM limit).

  If LLM unavailable:
    HIGH from trusted source  →  kept
    MEDIUM                    →  downgraded to LOW
    LOW web-search snippet    →  dropped
         │
         ▼
  Stage 3 · Writer  [Gemini 2.5 Flash → Groq fallback]
  ──────────────────────────────────────────────
  Financial table built deterministically first.
  Narrative generated from verified claims only —
  no outside knowledge, no invented facts.
         │
         ▼
  Stage 4 · Renderer
  ──────────────────────────────────────────────
  PPTX layout matched to professional one-pager
  template (rounded headers, §-bullet overview
  box, alternating-row financial table, product
  images, client logos + labels).
  Also saves Markdown and raw JSON.
```

---

## Project structure

```
company-one-pager/
├── main.py                     Entry point + CLI
├── requirements.txt
├── .env                        API keys (never committed)
│
├── cache/                      HTTP + search cache (24h TTL)
├── outputs/                    Generated one-pagers
│
└── src/
    ├── orchestrator.py         Stage 0: entity disambiguation
    ├── citation_engine.py      Stage 2: claim verification
    ├── writer.py               Stage 3: one-pager generation
    ├── renderer.py             Stage 4: PPTX + Markdown output
    │
    ├── agents/
    │   ├── web_researcher.py   Website · Wikipedia · search
    │   ├── financial_agent.py  Screener.in · yfinance · news
    │   ├── product_agent.py    Products · client discovery
    │   ├── mca_agent.py        MCA21 registry data
    │   └── annual_report_agent.py  IR page → PDF → claims
    │
    └── utils/
        ├── claim.py            Core data model — every fact is a Claim
        ├── cache.py            Disk-backed HTTP + search cache
        ├── dedup.py            Claim deduplication + source ranking
        ├── scraper.py          HTTP client · BeautifulSoup · DuckDuckGo
        └── logger.py           Rich-formatted terminal logger
```

---

## Models and services

| Component | Model / Service | Why |
|---|---|---|
| Disambiguation | Groq `llama-3.3-70b-versatile` | Best reasoning on free tier |
| Citation verification | Groq `llama-3.1-8b-instant` | 8× cheaper tokens; adequate for binary verify |
| One-pager writer | Gemini 2.5 Flash → Groq fallback | JSON-mode, temperature 0; Groq as backup on 503 |
| Web search | DuckDuckGo HTML (no key needed) | Serialised via threading.Lock to avoid 202 throttle |
| Financial data | Screener.in public pages | Structured multi-year data; highest source trust |
| Company registry | Zauba Corp (MCA21 proxy) | Public MCA data without login |
| Wikipedia | Mobile REST API + DDG fallback | Desktop API 403s from server IPs |
| Annual reports | PyMuPDF keyword extraction | Local PDF processing, no OCR cost |

---

## Confidence levels

| Level | Meaning | Fate |
|---|---|---|
| **HIGH** | Source text directly supports the value | Kept |
| **MEDIUM** | Source partially or indirectly supports it | Kept |
| **LOW** | Source is vague or weakly related | Kept with caveat |
| **NOT_FOUND** | Cannot be verified — dropped | Never appears in output |

The system writes "Not available in public sources" rather than filling gaps. An analyst can trust that every line in the output traces to a real, retrievable source.

---

## Known limitations

**Listed companies (e.g. Bharat Forge)** produce strong output. Screener.in provides clean multi-year financials; the annual report agent retrieves the latest investor PDF; web research fills products and clients.

**Unlisted companies (e.g. Brakes India)** are intentionally sparse. No IR site, no public financials, MCA filings are paywalled. The system surfaces what it can find and marks everything else "not available" — it does not invent figures.

**Groq free tier** has a 100K token/day limit. The citation engine uses `llama-3.1-8b-instant` and bypasses LLM for trusted sources to stay well within this. On a second back-to-back run the limit can still be reached; wait ~1 hour or upgrade to Groq Dev tier.

**DuckDuckGo** rate-limits server IPs. All DDG calls are serialised through a `threading.Lock` with a 3–6s delay; on 202 responses the code waits 10s and retries once.

**Product images** are only included when an `<img>` tag appears near a product heading in the scraped HTML. Most sites load images via JavaScript, so coverage is limited.

---

## Sample outputs

`outputs/Bharat_Forge_Limited/` — data-rich listed company (NSE: BHARATFORG)

`outputs/Brakes_India_Private_Limited/` — data-sparse unlisted company (TVS Group)

The gap between the two outputs is intentional — it shows the system handling the two extremes honestly rather than papering over missing data.