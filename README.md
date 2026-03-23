# World Bank Documents MCP Server

A local MCP (Model Context Protocol) server that wraps the **World Bank Documents & Reports API**, connected to a free LLM so you can ask natural language questions and receive answers grounded in real World Bank publications.

The system works end-to-end: a user types a question, the LLM decides which tool(s) to call, the MCP server executes those calls against the World Bank API, and the LLM synthesises a final answer.

---

## LLM Choice

Three models were evaluated during development and testing.

### 1. `llama-3.3-70b-versatile` (Groq) — first choice

This was the initial model. Tool calling was reliable and the agentic workflow worked correctly — the model consistently followed the discovery → filter pattern, paginated results when needed, and used sort parameters appropriately. The only limitation was the free tier daily limit of **100,000 tokens/day**, which was exhausted quickly during iterative testing sessions.

### 2. `llama-3.1-8b-instant` (Groq) — tried for higher token limits

Switched to this model for its **500,000 tokens/day** limit. However it proved unreliable for multi-step tool use:
- Passed empty strings `""` for optional parameters instead of omitting them
- Used non-existent parameter names (`offset_rows`)
- Used invalid field names (`title`, `author` instead of `display_title`, `abstracts`)
- Hallucinated document titles and URLs that do not exist
- Generated multiple tool calls in a single malformed block

Not suitable for this use case.

### 3. `meta-llama/llama-4-scout-17b-16e-instruct` (Groq) — final choice ✓

**500,000 tokens/day**, good tool use reliability, and a newer architecture. Handles multi-step agentic loops correctly — calls `get_facets` before filtering, uses sort parameters for recency queries, and follows the discovery workflow. Occasional quirks (e.g. passing `rows` as a string `"5"` instead of integer `5`) were handled defensively in the server with `Union[int, str]` Pydantic validation.

**Why Groq?** All three models above are available on Groq's free tier. Groq uses LPU hardware which gives ~1–2s per call — the fastest free cloud inference available. It also exposes an OpenAI-compatible `/v1/chat/completions` endpoint which makes client integration straightforward.

---

## Setup

### 1. Install dependencies

```bash
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Get a free Groq API key

1. Go to [console.groq.com](https://console.groq.com) and sign up (no credit card required)
2. Create an API key under **API Keys**

### 3. Configure your environment

```bash
cp .env.example .env
# Edit .env and set GROQ_API_KEY=your_key_here
```

Or export directly:

```bash
export GROQ_API_KEY=gsk_your_key_here
```

### 4. Run

```bash
python client/agent.py "Your question here"
```

---

## Example Questions & Outputs

### 1. What World Bank reports exist on climate resilience in Kenya?

```
Tools available: ['search_documents', 'filter_documents', 'get_document', 'get_facets']

[Iteration 1] Calling LLM...
  → Tool call: search_documents({
  "input": {
    "fields": "display_title,docdt,pdfurl,docty,majdocty,count,lang,admreg,abstracts",
    "language": "English",
    "offset": 0,
    "query": "climate resilience Kenya",
    "rows": 5,
    "sort_by": "docdt",
    "sort_order": "desc"
  }
})
  ← Result preview: {"total": 859, "returned": 5, "documents": [...]}

[Iteration 2] Calling LLM...

────────────────────────────────────────────────────────────
FINAL ANSWER:
────────────────────────────────────────────────────────────
The World Bank has published several reports on climate resilience in Kenya.
Here are a few examples:

1. "Securing Water for People, Food, and the Planet : WRG Annual Report 2025
   - Key Highlights" (2026-03-19)

2. "Kenya - Coastal Region Water Security and Climate Resilience Project -
   Procurement Plan" (2026-03-13)

3. "Kenya - Kenya Watershed Services Improvement Project - Procurement Plan"
   (2026-03-11)

4. "Kenya - Coastal Region Water Security and Climate Resilience Project :
   Additional Financing" (2026-03-03)

These reports can be accessed through the World Bank's document portal.
```

---

### 2. What document types does the World Bank publish most frequently?

```
Tools available: ['search_documents', 'filter_documents', 'get_document', 'get_facets']

[Iteration 1] Calling LLM...
  → Tool call: get_facets({
  "input": {
    "field": "docty_exact"
  }
})
  ← Result preview: {"total_documents": 593267, "facets": {"docty_exact": [
      {"value": "Procurement Plan", "count": 134235},
      {"value": "Implementation Status and Results Report", "count": 57541},
      {"value": "Auditing Document", "count": 28414},
      {"value": "Working Paper", "count": 26889},
      {"value": "Brief", "count": 24462} ...]}}

[Iteration 2] Calling LLM...

────────────────────────────────────────────────────────────
FINAL ANSWER:
────────────────────────────────────────────────────────────
The World Bank publishes a variety of document types, but the most frequent
ones are:

1. Procurement Plan (134,235 documents)
2. Implementation Status and Results Report (57,541 documents)
3. Auditing Document (28,414 documents)
4. Working Paper (26,889 documents)
5. Brief (24,462 documents)

These document types are among the most common, with Procurement Plan being
the most frequently published.
```

---

### 3. Find documents about education financing in Sub-Saharan Africa published between 2019 and 2022.

```
Tools available: ['search_documents', 'filter_documents', 'get_document', 'get_facets']

[Iteration 1] Calling LLM...
  → Tool call: get_facets({
  "input": {
    "field": "theme_exact"
  }
})
  ← Result preview: {"total_documents": 593267, "facets": {"theme_exact": [{"value": "FY17 - Climate change", "count": 185763}, {"value": "FY17 - Rural Development", "count": 153249}, {"value": "FY17 - Mitigation", "count": 149746}, {"value": "FY17 - Adaptation", "count": 142726}, {"value": "FY17 - Jobs", "count": 1229...
[Iteration 2] Calling LLM...
  → Tool call: filter_documents({
  "input": {
    "country": "Sub-Saharan Africa",
    "end_date": "2022-12-31",
    "query": "education financing",
    "start_date": "2019-01-01",
    "topic": "Education"
  }
})
  ← Result preview: {"total": 1334, "returned": 5, "documents": [{"id": "31210440", "admreg": "Other", "count": "World", "docty": "Report", "lang": "English", "entityids": {"entityid": "090224b086e41af1_1_0"}, "docdt": "2019-06-28T04:00:00Z", "majdocty": "Publications & Research", "abstracts": {"cdata!": "Sub-Saharan A...
[Iteration 3] Calling LLM...

────────────────────────────────────────────────────────────
FINAL ANSWER:
────────────────────────────────────────────────────────────
Documents about education financing in Sub-Saharan Africa published between 2019 and 2022:

1. Early-Stage Financing in Green Sectors in Sub-Saharan Africa (June 28, 2019)
2. The Skills Balancing Act in Sub-Saharan Africa: Investing in Skills for Productivity, Inclusivity, and Adaptability (December 31, 2019)
3. Togo - COVID-19 Education Response Project (August 18, 2020)
4. Uganda - COVID-19 Emergency Education Response Project (August 31, 2020)
5. Disclosable Restructuring Paper - Sudan Basic Education Emergency Support (February 12, 2021)
```