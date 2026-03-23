"""
World Bank Documents MCP Server
================================
A FastMCP server that exposes four tools for searching, filtering,
retrieving, and discovering World Bank publications via the public
Documents & Reports API (no authentication required).
"""

import httpx
import xml.etree.ElementTree as ET
from typing import Optional
from pydantic import BaseModel, Field, field_validator
from typing import Union
from fastmcp import FastMCP

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

WB_API_BASE = "https://search.worldbank.org/api/v3/wds"
DEFAULT_FIELDS = "display_title,docdt,pdfurl,docty,majdocty,count,lang,admreg,abstracts"
REQUEST_TIMEOUT = 20  # seconds

# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

mcp = FastMCP(
    name="WorldBankDocsMCP",
    instructions=(
        "You have access to the World Bank Documents & Reports API. "
        "Use search_documents for free-text queries, filter_documents for "
        "structured filters (country, topic, date range), get_document to "
        "fetch full metadata for a known document ID, and get_facets to "
        "discover all distinct values for a field (e.g. languages, topics)."
    ),
)

# ---------------------------------------------------------------------------
# Shared HTTP helper
# ---------------------------------------------------------------------------


def _call_wb_api(params: dict) -> dict:
    """Make a GET request to the WB API and return parsed JSON."""
    # Strip out any empty string values — the 8B model sometimes passes ""
    # for optional fields instead of omitting them, which corrupts API queries.
    params = {k: v for k, v in params.items() if v != "" and v is not None}
    params.setdefault("format", "json")
    try:
        response = httpx.get(WB_API_BASE, params=params, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        return response.json()
    except httpx.TimeoutException:
        raise RuntimeError("World Bank API request timed out. Please try again.")
    except httpx.HTTPStatusError as exc:
        raise RuntimeError(
            f"World Bank API returned HTTP {exc.response.status_code}: {exc.response.text[:200]}"
        )
    except Exception as exc:
        raise RuntimeError(f"Unexpected error calling World Bank API: {exc}")


def _extract_documents(raw: dict) -> list[dict]:
    """
    The WB API returns documents under raw['documents'] as a dict whose
    values are document objects — but it also injects a 'facets' key.
    This helper strips 'facets' and returns a clean list of documents.
    """
    docs_dict = raw.get("documents", {})
    return [v for k, v in docs_dict.items() if k != "facets" and isinstance(v, dict)]


# ---------------------------------------------------------------------------
# Tool 1 — search_documents
# ---------------------------------------------------------------------------


class SearchDocumentsInput(BaseModel):
    query: str = Field(
        ...,
        min_length=1,
        description="Full-text search string (e.g. 'climate resilience Kenya'). Must not be empty.",
    )
    language: Optional[str] = Field(
        None,
        description=(
            "Filter by language using the WB language code, e.g. 'English', "
            "'French', 'Spanish'. Leave blank for all languages."
        ),
    )
    fields: Optional[str] = Field(
        None,
        description=(
            "Comma-separated list of fields to return per document. "
            f"Defaults to: {DEFAULT_FIELDS}"
        ),
    )
    rows: Union[int, str] = Field(
        5,
        description="Number of results to return (1–50). Default is 5.",
    )
    offset: Union[int, str] = Field(
        0,
        description="Pagination offset (0-based). Default is 0.",
    )

    @field_validator("rows", "offset", mode="before")
    @classmethod
    def coerce_to_int(cls, v):
        """Accept string integers from models that serialize numbers as strings."""
        try:
            return int(v)
        except (ValueError, TypeError):
            return v

    sort_by: Optional[str] = Field(
        None,
        description=(
            "Sort results by a field. Use 'docdt' to sort by document date. "
            "Combine with sort_order to get most recent first. "
            "Only used when qterm is provided."
        ),
    )
    sort_order: Optional[str] = Field(
        None,
        description=(
            "Sort order: 'asc' for oldest first, 'desc' for newest first. "
            "Use 'desc' with sort_by='docdt' to find the most recent documents."
        ),
    )


@mcp.tool()
def search_documents(input: SearchDocumentsInput) -> dict:
    """
    Full-text search across World Bank document titles, abstracts, countries,
    and project names.

    Use this tool when the user asks a broad question like:
      - "What reports exist on climate resilience?"
      - "Find documents about education in Sub-Saharan Africa."
      - "Find the most recent X" → use sort_by='docdt', sort_order='desc'

    Returns a list of matching documents with key metadata fields plus a
    total result count. Use the 'offset' parameter to paginate through results.

    Args:
        input.query:      Free-text search string.
        input.language:   Optional language filter (e.g. 'English').
        input.fields:     Fields to return per document.
        input.rows:       Number of results (1–50).
        input.offset:     Pagination offset.
        input.sort_by:    Field to sort by, e.g. 'docdt' for date.
        input.sort_order: 'asc' or 'desc'. Use 'desc' for most recent first.

    Returns:
        {"total": int, "documents": [list of document dicts]}
    """
    params: dict = {
        "qterm": input.query,
        "fl": input.fields or DEFAULT_FIELDS,
        "rows": input.rows,
        "os": input.offset,
    }
    if input.language:
        params["lang_exact"] = input.language
    if input.sort_by:
        params["srt"] = input.sort_by
    if input.sort_order:
        params["order"] = input.sort_order

    raw = _call_wb_api(params)
    documents = _extract_documents(raw)
    total = int(raw.get("total", len(documents)))

    return {"total": total, "returned": len(documents), "documents": documents}


# ---------------------------------------------------------------------------
# Tool 2 — filter_documents
# ---------------------------------------------------------------------------


class FilterDocumentsInput(BaseModel):
    country: Optional[str] = Field(
        None,
        description="Exact country name to filter by, e.g. 'Kenya', 'Brazil'.",
    )
    topic: Optional[str] = Field(
        None,
        description=(
            "Exact topic name, e.g. 'Education', 'Climate Change'. "
            "Call get_facets(field='topic_exact') to see all valid values."
        ),
    )
    document_type: Optional[str] = Field(
        None,
        description=(
            "Exact specific document type from get_facets(field='docty_exact'), "
            "e.g. 'Working Paper', 'Procurement Plan', 'Brief'. "
            "Do NOT use major category names like 'Economic & Sector Work' or "
            "'Project Documents' here — those are majdocty values, not docty values. "
            "Call get_facets(field='docty_exact') to see all valid values."
        ),
    )
    start_date: Optional[str] = Field(
        None,
        description="Start of date range in YYYY-MM-DD format, e.g. '2019-01-01'.",
    )
    end_date: Optional[str] = Field(
        None,
        description="End of date range in YYYY-MM-DD format, e.g. '2022-12-31'.",
    )
    query: Optional[str] = Field(
        None,
        description="Optional free-text query to combine with the filters.",
    )
    fields: Optional[str] = Field(
        None,
        description=f"Fields to return. Defaults to: {DEFAULT_FIELDS}",
    )
    rows: Union[int, str] = Field(5, description="Results per page (1–50).")
    offset: Union[int, str] = Field(0, description="Pagination offset.")
    sort_by: Optional[str] = Field(
        None,
        description="Field to sort by, e.g. 'docdt' for date.",
    )
    sort_order: Optional[str] = Field(
        None,
        description="'asc' for oldest first, 'desc' for newest first.",
    )

    @field_validator("rows", "offset", mode="before")
    @classmethod
    def coerce_to_int(cls, v):
        """Accept string integers from models that serialize numbers as strings."""
        try:
            return int(v)
        except (ValueError, TypeError):
            return v


@mcp.tool()
def filter_documents(input: FilterDocumentsInput) -> dict:
    """
    Filter World Bank documents by structured criteria: country, topic,
    document type, and/or date range.

    Use this tool when the user specifies concrete filter criteria such as:
      - "Find education documents from Kenya published between 2019 and 2022."
      - "Show project documents on water and sanitation in Brazil."

    At least one filter (country, topic, document_type, start_date, end_date,
    or query) should be provided; otherwise, prefer search_documents.

    Args:
        input.country:       Exact country name.
        input.topic:         Exact topic name.
        input.document_type: Exact document type.
        input.start_date:    Start date (YYYY-MM-DD).
        input.end_date:      End date (YYYY-MM-DD).
        input.query:         Optional free-text query.
        input.fields:        Fields to return.
        input.rows:          Results per page.
        input.offset:        Pagination offset.

    Returns:
        {"total": int, "returned": int, "documents": [list of document dicts]}
    """
    params: dict = {
        "fl": input.fields or DEFAULT_FIELDS,
        "rows": input.rows,
        "os": input.offset,
    }
    if input.query:
        params["qterm"] = input.query
    if input.country:
        params["count_exact"] = input.country
    if input.topic:
        params["topic_exact"] = input.topic
    if input.document_type:
        params["docty_exact"] = input.document_type
    if input.start_date:
        params["strdate"] = input.start_date
    if input.end_date:
        params["enddate"] = input.end_date
    if input.sort_by:
        params["srt"] = input.sort_by
    if input.sort_order:
        params["order"] = input.sort_order

    raw = _call_wb_api(params)
    documents = _extract_documents(raw)
    total = int(raw.get("total", len(documents)))

    # If filters returned 0 results, the values may not be exact matches.
    # Retry using only qterm + date range, dropping country/topic/doctype exact filters.
    # This handles cases like region names ("Sub-Saharan Africa") or guessed topic values.
    if total == 0 and any([input.country, input.topic, input.document_type]):
        fallback_params = {
            k: v for k, v in params.items()
            if k not in ("count_exact", "topic_exact", "docty_exact")
        }
        # Build a combined qterm from the failed exact-filter values + any existing qterm
        extra_terms = " ".join(filter(None, [
            input.country,
            input.topic,
            input.document_type,
            fallback_params.get("qterm", ""),
        ]))
        fallback_params["qterm"] = extra_terms.strip()
        raw = _call_wb_api(fallback_params)
        documents = _extract_documents(raw)
        total = int(raw.get("total", len(documents)))
        dropped = [
            f"country='{input.country}'" if input.country else None,
            f"topic='{input.topic}'" if input.topic else None,
            f"document_type='{input.document_type}'" if input.document_type else None,
        ]
        dropped_str = ", ".join(filter(None, dropped))
        return {
            "total": total,
            "returned": len(documents),
            "documents": documents,
            "note": (
                f"Exact filters [{dropped_str}] returned 0 results. "
                "Retried automatically using these values as keywords in qterm instead. "
                "Use get_facets to discover valid exact filter values."
            ),
        }

    return {"total": total, "returned": len(documents), "documents": documents}


# ---------------------------------------------------------------------------
# Tool 3 — get_document
# ---------------------------------------------------------------------------


class GetDocumentInput(BaseModel):
    document_id: str = Field(
        ...,
        description=(
            "The World Bank document ID. Use the numeric 'id' field found inside "
            "each document returned by search_documents or filter_documents "
            "(e.g. '33295056'). Do NOT use the 'D'-prefixed dict key "
            "(e.g. 'D33295056') — pass only the numeric part. A leading 'D' is "
            "stripped automatically if accidentally included."
        ),
    )
    fields: Optional[str] = Field(
        None,
        description=(
            "Comma-separated list of fields to return. "
            "Defaults to all available fields."
        ),
    )


@mcp.tool()
def get_document(input: GetDocumentInput) -> dict:
    """
    Retrieve full metadata for a single World Bank document by its ID.

    Use this tool when you already have a document ID and need complete details
    such as abstract, authors, project name, countries, URLs, etc.

    The ID to pass is the numeric string in the 'id' field of any document
    returned by search_documents or filter_documents (e.g. '33295056').
    NOTE: The API returns documents under 'D'-prefixed keys (e.g. 'D33295056')
    but the query parameter must be the bare numeric ID. This tool strips any
    accidental 'D' prefix automatically.

    Args:
        input.document_id: Numeric document ID (e.g. '33295056').
                           A leading 'D' is stripped automatically if present.
        input.fields:      Fields to return (defaults to all).

    Returns:
        A dict of all metadata fields for the requested document, or an
        error message if the document is not found.
    """
    # Strip accidental 'D' prefix — API dict keys look like 'D33295056'
    # but the query parameter must be the bare numeric ID '33295056'.
    clean_id = input.document_id[1:] if input.document_id.startswith("D") else input.document_id

    params: dict = {"id": clean_id}
    if input.fields:
        params["fl"] = input.fields

    raw = _call_wb_api(params)
    documents = _extract_documents(raw)

    if not documents:
        return {"error": f"No document found with ID '{clean_id}' (input was: '{input.document_id}')."}

    return {"document": documents[0]}


# ---------------------------------------------------------------------------
# Tool 4 — get_facets
# ---------------------------------------------------------------------------


# Validated facet fields — confirmed working with fct parameter (XML format).
# topic_exact is NOT included — the WB API returns no facets for it despite 200 status.
VALID_FACET_FIELDS = {
    "lang_exact",
    "count_exact",
    "docty_exact",
    "theme_exact",
    "majdocty_exact",
    "admreg_exact",
}


class GetFacetsInput(BaseModel):
    field: str = Field(
        ...,
        description=(
            "The field (or comma-separated fields) to retrieve distinct values for. "
            "Valid fields (confirmed working): "
            "'lang_exact' (all languages), "
            "'count_exact' (all countries), "
            "'docty_exact' (all specific document types), "
            "'majdocty_exact' (all major document categories), "
            "'theme_exact' (all themes), "
            "'admreg_exact' (all WB administrative regions). "
            "NOTE: 'topic_exact' does NOT work with this API — do not use it. "
            "Multiple fields can be requested at once e.g. 'lang_exact,docty_exact'."
        ),
    )
    query: Optional[str] = Field(
        None,
        description=(
            "Optional free-text query to scope facet values to a subset of documents "
            "(e.g. query='Kenya' to see document types only for Kenya documents)."
        ),
    )


@mcp.tool()
def get_facets(input: GetFacetsInput) -> dict:
    """
    Return all distinct values and their exact document counts for one or more
    metadata fields, using the World Bank API's native facet mechanism.

    This is a discovery tool — use it to find valid filter values BEFORE calling
    filter_documents. Examples:
      - "What languages does the World Bank publish in?" → field='lang_exact'
      - "What document types exist?" → field='docty_exact'
      - "What countries have WB documents?" → field='count_exact'
      - "What themes exist for Kenya docs?" → field='theme_exact', query='Kenya'
      - "What major document categories exist?" → field='majdocty_exact'

    IMPORTANT: 'topic_exact' does NOT work with the WB facet API — it returns
    empty results. Use 'theme_exact' for topic/theme discovery instead.

    NOTE: The WB API's fct parameter only works with XML format. This tool
    requests XML internally, parses it, and returns clean JSON.

    Args:
        input.field:  Field name(s) to get facet values for.
                      Must be one of the valid fields listed above.
        input.query:  Optional free-text query to scope results.

    Returns:
        {"total_documents": int, "facets": {"field_name": [{"value": str, "count": int}, ...]}}
    """
    # Validate fields before hitting the API
    requested = {f.strip() for f in input.field.split(",")}
    invalid = requested - VALID_FACET_FIELDS
    if invalid:
        return {
            "error": (
                f"Invalid facet field(s): {invalid}. "
                f"Valid fields are: {sorted(VALID_FACET_FIELDS)}. "
                "Note: 'topic_exact' is not supported by the WB API facet endpoint."
            )
        }
    params: dict = {
        "format": "xml",   # fct only works in XML format
        "fct": input.field,
        "rows": 0,         # we only want facet counts, not documents
    }
    if input.query:
        params["qterm"] = input.query

    try:
        response = httpx.get(WB_API_BASE, params=params, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        xml_text = response.text
    except httpx.TimeoutException:
        raise RuntimeError("World Bank API request timed out. Please try again.")
    except httpx.HTTPStatusError as exc:
        raise RuntimeError(
            f"World Bank API returned HTTP {exc.response.status_code}: {exc.response.text[:200]}"
        )
    except Exception as exc:
        raise RuntimeError(f"Unexpected error calling World Bank API: {exc}")

    # Parse the XML response
    # Structure: <documents total="N">
    #              <facets name="lang_exact">
    #                <lang_exact name="English" label="English">450000</lang_exact>
    #                ...
    #              </facets>
    #            </documents>
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise RuntimeError(f"Failed to parse XML response from World Bank API: {exc}")

    total = int(root.attrib.get("total", 0))
    result_facets: dict = {}

    for facets_el in root.findall("facets"):
        field_name = facets_el.attrib.get("name", "")
        values = []
        for child in facets_el:
            label = child.attrib.get("label") or child.attrib.get("name", "")
            try:
                count = int(child.text.strip()) if child.text else 0
            except (ValueError, AttributeError):
                count = 0
            if label:
                values.append({"value": label, "count": count})
        # Already sorted by count desc by the API, but ensure it
        values.sort(key=lambda x: x["count"], reverse=True)
        result_facets[field_name] = values

    return {
        "total_documents": total,
        "facets": result_facets,
    }


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mcp.run(transport="stdio")