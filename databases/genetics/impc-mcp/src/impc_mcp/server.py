"""FastMCP server for the International Mouse Phenotyping Consortium API.

Programmatic access documentation:
https://www.mousephenotype.org/help/programmatic-data-access/

IMPC exposes its data through Apache Solr cores under:
https://www.ebi.ac.uk/mi/impc/solr/{core}/select
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import os
import re
from typing import Any
from urllib.parse import quote

import httpx
from mcp.server.fastmcp import FastMCP

SOLR_BASE_URL = os.getenv("IMPC_SOLR_BASE_URL", "https://www.ebi.ac.uk/mi/impc/solr").rstrip("/")
SOLRDOC_BASE_URL = os.getenv("IMPC_SOLRDOC_BASE_URL", "https://www.ebi.ac.uk/mi/impc/solrdoc").rstrip("/")
TIMEOUT_SECONDS = float(os.getenv("IMPC_TIMEOUT_SECONDS", "60"))
DEFAULT_MAX_RESPONSE_CHARS = int(os.getenv("IMPC_MAX_RESPONSE_CHARS", "200000"))
ABSOLUTE_MAX_RESPONSE_CHARS = int(os.getenv("IMPC_ABSOLUTE_MAX_RESPONSE_CHARS", "10000000"))
MAX_ROWS = int(os.getenv("IMPC_MAX_ROWS", "100000"))

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

CORE_DOCS: dict[str, str] = {
    "experiment": "experiment.html",
    "genotype-phenotype": "genotype-phenotype.html",
    "impc_images": "impc-images.html",
    "phenodigm": "phenodigm.html",
    "gene": "gene.html",
    "mp": "mp.html",
    "pipeline": "pipeline.html",
    "product": "product.html",
    "statistical-result": "statistical-result.html",
}

CORE_DESCRIPTIONS: dict[str, str] = {
    "experiment": "Raw measurements collected on individual specimens.",
    "genotype-phenotype": "Phenotype calls: associations between mutant genotypes and observed abnormal phenotypes.",
    "impc_images": "Image metadata and download URLs for IMPC/OMERO image files.",
    "phenodigm": "Disease-model association scores and phenotype mappings.",
    "gene": "Gene-centric summaries, alleles, products, and phenotype annotations.",
    "mp": "Mammalian Phenotype ontology terms and hierarchy metadata.",
    "pipeline": "IMPReSS pipelines, procedures, parameters, and ontology annotations.",
    "product": "Mouse production/ordering products such as alleles, colonies, ES cells, and vectors.",
    "statistical-result": "Statistical analyses, p-values, effect sizes, and abnormal phenotype calls.",
}

PHENODIGM_DEFAULT_FIELDS = (
    "marker_id,marker_symbol,model_id,model_description,model_genetic_background,"
    "disease_id,disease_term,association_curated,disease_model_avg_norm,disease_model_max_norm"
)

mcp = FastMCP(
    "impc",
    instructions=(
        "Access International Mouse Phenotyping Consortium (IMPC) data through "
        "the documented Solr API. Use query_solr for arbitrary Solr queries or "
        "the domain-specific tools for common gene, phenotype, statistical, "
        "experiment, image, disease-model, IMPReSS pipeline, and product lookups. "
        "Large responses are truncated by default."
    ),
)


def _bounded_max(max_response_chars: int | None) -> int:
    if max_response_chars is None:
        max_response_chars = DEFAULT_MAX_RESPONSE_CHARS
    return max(1_000, min(int(max_response_chars), ABSOLUTE_MAX_RESPONSE_CHARS))


def _validate_core(core: str) -> str:
    if core not in CORE_DOCS:
        raise ValueError(f"core must be one of: {', '.join(sorted(CORE_DOCS))}")
    return core


def _validate_rows(rows: int) -> int:
    rows = int(rows)
    if rows < 0:
        raise ValueError("rows must be >= 0")
    if rows > MAX_ROWS:
        raise ValueError(f"rows is capped at {MAX_ROWS} for MCP use; use paging or bulk downloads")
    return rows


def _decode(content: bytes, content_type: str) -> str:
    encoding = "utf-8"
    match = re.search(r"charset=([^;]+)", content_type, re.IGNORECASE)
    if match:
        encoding = match.group(1).strip()
    return content.decode(encoding or "utf-8", errors="replace")


def _prepare_params(params: dict[str, Any] | None) -> list[tuple[str, str]]:
    """Prepare query params, preserving repeated Solr params such as fq."""
    items: list[tuple[str, str]] = []
    for key, value in (params or {}).items():
        if value is None or value == "":
            continue
        if isinstance(value, bool):
            items.append((key, "true" if value else "false"))
        elif isinstance(value, (list, tuple, set)):
            for item in value:
                if item is not None and item != "":
                    items.append((key, str(item)))
        else:
            items.append((key, str(value)))
    return items


def _fetch_url(
    url: str,
    params: dict[str, Any] | None = None,
    *,
    max_response_chars: int | None = None,
    expected_wt: str | None = None,
) -> dict[str, Any]:
    max_bytes = _bounded_max(max_response_chars)
    with httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=True) as client:
        request = client.build_request(
            "GET",
            url,
            params=_prepare_params(params),
            headers={"Accept": "application/json, text/csv, text/plain, text/html, */*"},
        )
        response = client.send(request, stream=True)
        content = bytearray()
        truncated = False
        try:
            for chunk in response.iter_bytes():
                if len(content) + len(chunk) > max_bytes:
                    remaining = max_bytes - len(content)
                    if remaining > 0:
                        content.extend(chunk[:remaining])
                    truncated = True
                    break
                content.extend(chunk)
        finally:
            response.close()

    content_type = response.headers.get("content-type", "")
    text = _decode(bytes(content), content_type)
    result: dict[str, Any] = {
        "url": str(response.request.url),
        "status_code": response.status_code,
        "content_type": content_type,
        "bytes_read": len(content),
        "truncated": truncated,
    }

    parsed: Any | None = None
    if not truncated and (expected_wt == "json" or "json" in content_type.lower() or text.lstrip().startswith(("{", "["))):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None

    if response.status_code >= 400:
        payload = parsed if parsed is not None else text
        raise RuntimeError(f"IMPC API request failed with HTTP {response.status_code}: {payload}")

    if parsed is not None:
        result["format"] = "json"
        result["data"] = parsed
        response_block = parsed.get("response") if isinstance(parsed, dict) else None
        if isinstance(response_block, dict):
            result["numFound"] = response_block.get("numFound")
            result["start"] = response_block.get("start")
            docs = response_block.get("docs")
            if isinstance(docs, list):
                result["docs_returned"] = len(docs)
        return result

    if expected_wt == "csv" or "csv" in content_type.lower():
        result["format"] = "csv"
        result["row_count_estimate"] = max(0, text.count("\n") - 1)
        result["data"] = text
        return result

    result["format"] = "text"
    result["data"] = text
    return result


def _solr_select(
    core: str,
    params: dict[str, Any],
    *,
    max_response_chars: int | None = None,
    wt: str = "json",
) -> dict[str, Any]:
    core = _validate_core(core)
    if "rows" in params and params["rows"] is not None:
        params["rows"] = _validate_rows(int(params["rows"]))
    if wt not in {"json", "csv"}:
        raise ValueError("wt must be 'json' or 'csv'")
    params = {**params, "wt": wt}
    url = f"{SOLR_BASE_URL}/{quote(core, safe='-_' )}/select"
    return _fetch_url(url, params, max_response_chars=max_response_chars, expected_wt=wt)


def _parse_json_object(value: str, *, name: str) -> dict[str, Any]:
    try:
        parsed = json.loads(value or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name} must be a JSON object string: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"{name} must decode to a JSON object")
    return parsed


def _parse_json_list(value: str, *, name: str) -> list[str]:
    try:
        parsed = json.loads(value or "[]")
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name} must be a JSON list string: {exc}") from exc
    if not isinstance(parsed, list):
        raise ValueError(f"{name} must decode to a JSON list")
    return [str(item) for item in parsed if item is not None and item != ""]


def _quote_value(value: str) -> str:
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _field_clause(field: str, value: str | None) -> str | None:
    if value is None or value == "":
        return None
    return f"{field}:{_quote_value(str(value))}"


def _contains_clause(field: str, value: str | None) -> str | None:
    if value is None or value == "":
        return None
    # Raw Solr token search for text-like fields. Quote multi-word input.
    value = str(value)
    if re.search(r"\s", value):
        return f"{field}:{_quote_value(value)}"
    return f"{field}:{value}"


def _combine_clauses(clauses: list[str | None]) -> str:
    filtered = [clause for clause in clauses if clause]
    if not filtered:
        return "*:*"
    return " AND ".join(filtered)


def _fields_or_default(fields: str | None, default: str | None = None) -> str | None:
    return fields if fields else default


def _extract_field_docs(html: str) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for match in re.finditer(r"<tr[^>]*>\s*<td[^>]*>(.*?)</td>\s*<td[^>]*>(.*?)</td>\s*<td[^>]*>(.*?)</td>", html, re.DOTALL | re.IGNORECASE):
        name, field_type, description = match.groups()
        clean = []
        for value in (name, field_type, description):
            value = re.sub(r"<[^>]+>", "", value)
            value = html_lib.unescape(value)
            value = re.sub(r"\s+", " ", value).strip()
            clean.append(value)
        if clean[0] and clean[0].lower() != "field name":
            rows.append({"name": clean[0], "type": clean[1], "description": clean[2]})
    return rows


def _docs_url_for_core(core: str) -> str:
    return f"{SOLRDOC_BASE_URL}/{CORE_DOCS[_validate_core(core)]}"


@mcp.resource("impc://api-summary")
def api_summary() -> str:
    """Summary of the IMPC Solr API exposed by this MCP server."""
    cores = "\n".join(f"- {core}: {description}" for core, description in CORE_DESCRIPTIONS.items())
    return f"""
International Mouse Phenotyping Consortium (IMPC) Solr API
Documentation: https://www.mousephenotype.org/help/programmatic-data-access/
Solr base URL: {SOLR_BASE_URL}
Solr field documentation: {SOLRDOC_BASE_URL}/

Available Solr cores:
{cores}

The API uses Apache Solr query syntax. Use rows/start for paging, fl for fields,
fq for filters, sort for ordering, and wt=json or wt=csv for output format.
Large responses are truncated by default; increase max_response_chars as needed.
""".strip()


@mcp.tool()
def list_cores() -> dict[str, Any]:
    """List IMPC Solr cores known to this server."""
    return {
        "solr_base_url": SOLR_BASE_URL,
        "solrdoc_base_url": SOLRDOC_BASE_URL,
        "cores": [
            {
                "core": core,
                "description": CORE_DESCRIPTIONS[core],
                "select_url": f"{SOLR_BASE_URL}/{core}/select",
                "field_docs_url": _docs_url_for_core(core),
            }
            for core in CORE_DOCS
        ],
    }


@mcp.tool()
def get_core_field_docs(
    core: str,
    search: str | None = None,
    limit: int = 200,
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Fetch parsed field names, types, and descriptions for an IMPC Solr core."""
    core = _validate_core(core)
    result = _fetch_url(_docs_url_for_core(core), max_response_chars=max_response_chars)
    fields = _extract_field_docs(result.get("data", ""))
    if search:
        needle = search.lower()
        fields = [
            field for field in fields
            if needle in field["name"].lower() or needle in field["description"].lower()
        ]
    return {
        "core": core,
        "description": CORE_DESCRIPTIONS[core],
        "field_docs_url": _docs_url_for_core(core),
        "count": len(fields),
        "fields": fields[: max(0, int(limit))],
    }


@mcp.tool()
def query_solr(
    core: str,
    q: str = "*:*",
    rows: int = 10,
    start: int = 0,
    fields: str | None = None,
    filter_queries_json: str = "[]",
    sort: str | None = None,
    wt: str = "json",
    extra_params_json: str = "{}",
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Run an arbitrary query against a supported IMPC Solr core.

    Args:
        core: One of list_cores(). Supported examples: experiment, gene,
            genotype-phenotype, statistical-result, impc_images, phenodigm.
        q: Solr query string, e.g. marker_symbol:Car4 or *:*.
        rows: Number of records to return; default 10.
        start: Offset for paging.
        fields: Optional comma-separated Solr fl list.
        filter_queries_json: JSON list of Solr fq strings.
        sort: Optional Solr sort string, e.g. p_value asc.
        wt: json or csv.
        extra_params_json: JSON object of additional Solr params.
    """
    if start < 0:
        raise ValueError("start must be >= 0")
    extra = _parse_json_object(extra_params_json, name="extra_params_json")
    fqs = _parse_json_list(filter_queries_json, name="filter_queries_json")
    params = {
        "q": q,
        "rows": rows,
        "start": start,
        "fl": fields,
        "fq": fqs,
        "sort": sort,
        **extra,
    }
    return _solr_select(core, params, max_response_chars=max_response_chars, wt=wt)


@mcp.tool()
def search_genes(
    marker_symbol: str | None = None,
    mgi_accession_id: str | None = None,
    text: str | None = None,
    rows: int = 10,
    start: int = 0,
    fields: str | None = None,
    wt: str = "json",
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Search the IMPC gene core by mouse marker symbol, MGI accession, or text."""
    q = _combine_clauses([
        _field_clause("marker_symbol", marker_symbol),
        _field_clause("mgi_accession_id", mgi_accession_id),
        _contains_clause("text", text),
    ])
    default_fields = "marker_symbol,mgi_accession_id,marker_name,chr_name,chr_start,chr_end,assignment_status,phenotype_status"
    return _solr_select(
        "gene",
        {"q": q, "rows": rows, "start": start, "fl": _fields_or_default(fields, default_fields)},
        max_response_chars=max_response_chars,
        wt=wt,
    )


@mcp.tool()
def search_raw_experiments(
    gene_symbol: str | None = None,
    gene_accession_id: str | None = None,
    parameter_stable_id: str | None = None,
    procedure_stable_id: str | None = None,
    pipeline_stable_id: str | None = None,
    phenotyping_center: str | None = None,
    zygosity: str | None = None,
    sex: str | None = None,
    colony_id: str | None = None,
    biological_sample_group: str | None = None,
    rows: int = 10,
    start: int = 0,
    fields: str | None = None,
    wt: str = "json",
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Search raw IMPC individual-specimen measurements in the experiment core."""
    q = _combine_clauses([
        _field_clause("gene_symbol", gene_symbol),
        _field_clause("gene_accession_id", gene_accession_id),
        _field_clause("parameter_stable_id", parameter_stable_id),
        _field_clause("procedure_stable_id", procedure_stable_id),
        _field_clause("pipeline_stable_id", pipeline_stable_id),
        _field_clause("phenotyping_center", phenotyping_center),
        _field_clause("zygosity", zygosity),
        _field_clause("sex", sex),
        _field_clause("colony_id", colony_id),
        _field_clause("biological_sample_group", biological_sample_group),
    ])
    default_fields = "gene_symbol,gene_accession_id,parameter_stable_id,parameter_name,procedure_stable_id,zygosity,sex,biological_sample_group,data_point,weight,phenotyping_center,colony_id"
    return _solr_select(
        "experiment",
        {"q": q, "rows": rows, "start": start, "fl": _fields_or_default(fields, default_fields)},
        max_response_chars=max_response_chars,
        wt=wt,
    )


@mcp.tool()
def search_statistical_results(
    marker_symbol: str | None = None,
    marker_accession_id: str | None = None,
    parameter_stable_id: str | None = None,
    procedure_stable_id: str | None = None,
    mp_term_id: str | None = None,
    phenotyping_center: str | None = None,
    zygosity: str | None = None,
    sex: str | None = None,
    significant: bool | None = None,
    rows: int = 10,
    start: int = 0,
    fields: str | None = None,
    sort: str | None = "p_value asc",
    wt: str = "json",
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Search statistical analyses including p-values, effect sizes, and MP calls."""
    q = _combine_clauses([
        _field_clause("marker_symbol", marker_symbol),
        _field_clause("marker_accession_id", marker_accession_id),
        _field_clause("parameter_stable_id", parameter_stable_id),
        _field_clause("procedure_stable_id", procedure_stable_id),
        _field_clause("mp_term_id", mp_term_id),
        _field_clause("phenotyping_center", phenotyping_center),
        _field_clause("zygosity", zygosity),
        _field_clause("sex", sex),
        _field_clause("significant", str(significant).lower()) if significant is not None else None,
    ])
    default_fields = "marker_symbol,marker_accession_id,parameter_stable_id,parameter_name,procedure_stable_id,mp_term_id,mp_term_name,p_value,effect_size,percentage_change,zygosity,sex,phenotyping_center"
    return _solr_select(
        "statistical-result",
        {
            "q": q,
            "rows": rows,
            "start": start,
            "fl": _fields_or_default(fields, default_fields),
            "sort": sort,
        },
        max_response_chars=max_response_chars,
        wt=wt,
    )


@mcp.tool()
def search_phenotype_calls(
    marker_symbol: str | None = None,
    marker_accession_id: str | None = None,
    parameter_stable_id: str | None = None,
    procedure_stable_id: str | None = None,
    mp_term_id: str | None = None,
    phenotyping_center: str | None = None,
    zygosity: str | None = None,
    sex: str | None = None,
    rows: int = 10,
    start: int = 0,
    fields: str | None = None,
    wt: str = "json",
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Search significant genotype-to-phenotype associations in genotype-phenotype."""
    q = _combine_clauses([
        _field_clause("marker_symbol", marker_symbol),
        _field_clause("marker_accession_id", marker_accession_id),
        _field_clause("parameter_stable_id", parameter_stable_id),
        _field_clause("procedure_stable_id", procedure_stable_id),
        _field_clause("mp_term_id", mp_term_id),
        _field_clause("phenotyping_center", phenotyping_center),
        _field_clause("zygosity", zygosity),
        _field_clause("sex", sex),
    ])
    default_fields = "marker_symbol,marker_accession_id,mp_term_id,mp_term_name,parameter_stable_id,parameter_name,procedure_stable_id,zygosity,sex,phenotyping_center"
    return _solr_select(
        "genotype-phenotype",
        {"q": q, "rows": rows, "start": start, "fl": _fields_or_default(fields, default_fields)},
        max_response_chars=max_response_chars,
        wt=wt,
    )


@mcp.tool()
def search_phenodigm_results(
    marker_id: str | None = None,
    marker_symbol: str | None = None,
    disease_id: str | None = None,
    disease_term: str | None = None,
    type: str = "disease_model_summary",
    association_curated: bool | None = None,
    rows: int = 10,
    start: int = 0,
    fields: str | None = PHENODIGM_DEFAULT_FIELDS,
    sort: str | None = "disease_model_max_norm desc",
    wt: str = "json",
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Search Phenodigm disease-model association scores.

    marker_id is usually an MGI ID such as MGI:98351; disease_id can be an
    OMIM/Orphanet/etc. identifier such as OMIM:105400.
    """
    q = _combine_clauses([
        _field_clause("type", type),
        _field_clause("marker_id", marker_id),
        _field_clause("marker_symbol", marker_symbol),
        _field_clause("disease_id", disease_id),
        _contains_clause("disease_term", disease_term),
        _field_clause("association_curated", str(association_curated).lower()) if association_curated is not None else None,
    ])
    return _solr_select(
        "phenodigm",
        {"q": q, "rows": rows, "start": start, "fl": fields, "sort": sort},
        max_response_chars=max_response_chars,
        wt=wt,
    )


@mcp.tool()
def search_images(
    parameter_stable_id: str | None = None,
    colony_id: str | None = None,
    phenotyping_center: str | None = None,
    gene_symbol: str | None = None,
    gene_accession_id: str | None = None,
    procedure_stable_id: str | None = None,
    zygosity: str | None = None,
    sex: str | None = None,
    rows: int = 10,
    start: int = 0,
    fields: str | None = None,
    wt: str = "json",
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Search image metadata and OMERO/download URLs in the impc_images core."""
    q = _combine_clauses([
        _field_clause("parameter_stable_id", parameter_stable_id),
        _field_clause("colony_id", colony_id),
        _field_clause("phenotyping_center", phenotyping_center),
        _field_clause("gene_symbol", gene_symbol),
        _field_clause("gene_accession_id", gene_accession_id),
        _field_clause("procedure_stable_id", procedure_stable_id),
        _field_clause("zygosity", zygosity),
        _field_clause("sex", sex),
    ])
    default_fields = "omero_id,download_url,jpeg_url,gene_symbol,gene_accession_id,parameter_stable_id,parameter_name,procedure_stable_id,phenotyping_center,colony_id,zygosity,sex"
    return _solr_select(
        "impc_images",
        {"q": q, "rows": rows, "start": start, "fl": _fields_or_default(fields, default_fields)},
        max_response_chars=max_response_chars,
        wt=wt,
    )


@mcp.tool()
def search_mp_terms(
    mp_id: str | None = None,
    term: str | None = None,
    parent_mp_id: str | None = None,
    child_mp_id: str | None = None,
    rows: int = 10,
    start: int = 0,
    fields: str | None = None,
    wt: str = "json",
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Search Mammalian Phenotype ontology terms in the IMPC mp core."""
    q = _combine_clauses([
        _field_clause("mp_id", mp_id),
        _contains_clause("mp_term", term),
        _field_clause("parent_mp_id", parent_mp_id),
        _field_clause("child_mp_id", child_mp_id),
    ])
    default_fields = "mp_id,mp_term,mp_definition,parent_mp_id,parent_mp_term,child_mp_id,child_mp_term,intermediate_mp_id,intermediate_mp_term"
    return _solr_select(
        "mp",
        {"q": q, "rows": rows, "start": start, "fl": _fields_or_default(fields, default_fields)},
        max_response_chars=max_response_chars,
        wt=wt,
    )


@mcp.tool()
def search_pipeline_parameters(
    parameter_stable_id: str | None = None,
    procedure_stable_id: str | None = None,
    pipeline_stable_id: str | None = None,
    mp_id: str | None = None,
    parameter_name: str | None = None,
    procedure_name: str | None = None,
    rows: int = 10,
    start: int = 0,
    fields: str | None = None,
    wt: str = "json",
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Search IMPReSS pipeline/procedure/parameter metadata in the pipeline core."""
    q = _combine_clauses([
        _field_clause("parameter_stable_id", parameter_stable_id),
        _field_clause("procedure_stable_id", procedure_stable_id),
        _field_clause("pipeline_stable_id", pipeline_stable_id),
        _field_clause("mp_id", mp_id),
        _contains_clause("parameter_name", parameter_name),
        _contains_clause("procedure_name", procedure_name),
    ])
    default_fields = "pipeline_stable_id,pipeline_name,procedure_stable_id,procedure_name,parameter_stable_id,parameter_name,observation_type,unit,mp_id,mp_term"
    return _solr_select(
        "pipeline",
        {"q": q, "rows": rows, "start": start, "fl": _fields_or_default(fields, default_fields)},
        max_response_chars=max_response_chars,
        wt=wt,
    )


@mcp.tool()
def search_products(
    marker_symbol: str | None = None,
    mgi_accession_id: str | None = None,
    allele_id: str | None = None,
    allele_symbol: str | None = None,
    colony_name: str | None = None,
    rows: int = 10,
    start: int = 0,
    fields: str | None = None,
    wt: str = "json",
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Search IMPC mouse production/ordering products in the product core."""
    q = _combine_clauses([
        _field_clause("marker_symbol", marker_symbol),
        _field_clause("mgi_accession_id", mgi_accession_id),
        _field_clause("allele_id", allele_id),
        _field_clause("allele_symbol", allele_symbol),
        _field_clause("associated_products_colony_names", colony_name),
    ])
    default_fields = "marker_symbol,mgi_accession_id,allele_symbol,allele_id,allele_name,allele_type,associated_products_colony_names,type,status,order_names,order_links,contact_names,contact_links"
    return _solr_select(
        "product",
        {"q": q, "rows": rows, "start": start, "fl": _fields_or_default(fields, default_fields)},
        max_response_chars=max_response_chars,
        wt=wt,
    )


def main() -> None:
    """Run the MCP server over stdio."""
    mcp.run()


if __name__ == "__main__":
    main()
