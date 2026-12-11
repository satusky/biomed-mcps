"""FastMCP server for the Jackson Laboratory Mouse Phenome Database (MPD).

API documentation: https://phenome.jax.org/about/api
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any
from urllib.parse import quote

import httpx
from mcp.server.fastmcp import FastMCP

BASE_URL = os.getenv("MPD_BASE_URL", "https://phenome.jax.org").rstrip("/")
TIMEOUT_SECONDS = float(os.getenv("MPD_TIMEOUT_SECONDS", "60"))
DEFAULT_MAX_RESPONSE_CHARS = int(os.getenv("MPD_MAX_RESPONSE_CHARS", "200000"))
ABSOLUTE_MAX_RESPONSE_CHARS = int(os.getenv("MPD_ABSOLUTE_MAX_RESPONSE_CHARS", "10000000"))

# Keep stdio transport clean; dependency request logs, if enabled by a client,
# should not be emitted at INFO level for every API call.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

mcp = FastMCP(
    "jax-mpd",
    instructions=(
        "Access the Jackson Laboratory Mouse Phenome Database (MPD) API. "
        "The tools wrap documented read-only HTTP GET endpoints at "
        "https://phenome.jax.org/about/api. Large responses are truncated by "
        "default; pass a larger max_response_chars value when needed."
    ),
)


def _segment(value: str | int, *, safe: str = "") -> str:
    """URL-encode a path segment while optionally preserving safe chars."""
    return quote(str(value), safe=safe)


def _clean_params(params: dict[str, Any] | None) -> dict[str, str]:
    """Drop empty params and convert Python values to MPD query strings."""
    cleaned: dict[str, str] = {}
    for key, value in (params or {}).items():
        if value is None or value == "":
            continue
        if isinstance(value, bool):
            if value:
                cleaned[key] = "yes"
            continue
        if isinstance(value, (list, tuple, set)):
            cleaned[key] = ",".join(str(item) for item in value)
            continue
        cleaned[key] = str(value)
    return cleaned


def _bounded_max(max_response_chars: int | None) -> int:
    if max_response_chars is None:
        max_response_chars = DEFAULT_MAX_RESPONSE_CHARS
    return max(1_000, min(int(max_response_chars), ABSOLUTE_MAX_RESPONSE_CHARS))


def _decode(content: bytes, content_type: str) -> str:
    encoding = "utf-8"
    if "charset=" in content_type.lower():
        encoding = content_type.lower().split("charset=", 1)[1].split(";", 1)[0].strip()
    return content.decode(encoding or "utf-8", errors="replace")


def _fetch(
    path: str,
    params: dict[str, Any] | None = None,
    *,
    max_response_chars: int | None = None,
    force_format: str | None = None,
) -> dict[str, Any]:
    """Fetch an MPD endpoint and return MCP-friendly metadata plus payload."""
    if not path.startswith("/"):
        path = f"/{path}"
    if not path.startswith("/api/"):
        raise ValueError("MPD paths must start with /api/")

    max_bytes = _bounded_max(max_response_chars)
    cleaned_params = _clean_params(params)

    with httpx.Client(base_url=BASE_URL, timeout=TIMEOUT_SECONDS, follow_redirects=True) as client:
        request = client.build_request(
            "GET",
            path,
            params=cleaned_params,
            headers={"Accept": "application/json, text/csv, text/plain, */*"},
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
    url = str(response.request.url)

    if response.status_code >= 400:
        error_payload: Any = text
        if not truncated and "json" in content_type.lower():
            try:
                error_payload = json.loads(text)
            except json.JSONDecodeError:
                pass
        raise RuntimeError(
            f"MPD API request failed with HTTP {response.status_code} for {url}: {error_payload}"
        )

    result: dict[str, Any] = {
        "url": url,
        "status_code": response.status_code,
        "content_type": content_type,
        "bytes_read": len(content),
        "truncated": truncated,
    }

    fmt = force_format
    parsed: Any | None = None
    # Even CSV-oriented endpoints return application/json for some errors or
    # metadata responses, so trust the content type over the requested format.
    if not truncated and "json" in content_type.lower():
        try:
            parsed = json.loads(text)
            fmt = "json"
        except json.JSONDecodeError:
            parsed = None

    if fmt == "json" and parsed is not None:
        result["format"] = "json"
        result["data"] = parsed
        if isinstance(parsed, list):
            result["item_count"] = len(parsed)
        elif isinstance(parsed, dict):
            for key in ("count", "rowcount"):
                if key in parsed:
                    result[key] = parsed[key]
        return result

    if fmt == "csv" or "csv" in content_type.lower():
        result["format"] = "csv"
        result["row_count_estimate"] = max(0, text.count("\n") - 1)
        result["data"] = text
        return result

    result["format"] = "text"
    result["data"] = text
    return result


def _require_exactly_one(**values: Any) -> None:
    provided = [name for name, value in values.items() if value is not None and value != ""]
    if len(provided) != 1:
        names = ", ".join(values)
        raise ValueError(f"Provide exactly one of: {names}")


def _require_lims_criteria(
    *,
    alltime: bool,
    genotype_id: str | None,
    startdate: str | None,
    enddate: str | None,
    jrnum: str | None,
    gene: str | None,
) -> None:
    has_date_range = bool(startdate or enddate)
    if has_date_range and not (startdate and enddate):
        raise ValueError("startdate and enddate must be supplied together")
    if not any([alltime, genotype_id, startdate and enddate, jrnum, gene]):
        raise ValueError(
            "The MPD limsdata endpoint requires one or more criteria: alltime, "
            "genotype_id, startdate+enddate, jrnum, or gene."
        )


@mcp.resource("mpd://api-summary")
def api_summary() -> str:
    """Summary of MPD API endpoint groups exposed by this MCP server."""
    return """
Jackson Laboratory Mouse Phenome Database (MPD) API
Base URL: https://phenome.jax.org
Documentation: https://phenome.jax.org/about/api

Endpoint groups exposed as MCP tools:
- Projects and datasets: /api/projects, /api/project_filters, project dataset/strains/publications/markers, investigators
- Phenotype measured data: animal values, shared animal checks, LS means, strain means
- Phenotype metadata: measure info, series info, measures by ontology term
- KOMP/JaxLIMS: procedures, fields, measures, animal data, genotypes, precomputed effects
- SNPs and genes: SNP data retrieval and MGI gene/marker info
- Strains: strain nomenclature and MPD/JAX strain validation
- Utility: TCI UUID generation

Most endpoints return JSON by default. Some data-heavy endpoints can return CSV.
Large responses are truncated by default; increase max_response_chars when needed.
""".strip()


@mcp.tool()
def mpd_api_get(path: str, params_json: str = "{}", max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS) -> dict[str, Any]:
    """Call any documented MPD /api/ HTTP GET endpoint.

    Args:
        path: API path beginning with /api/, e.g. /api/projects.
        params_json: JSON object encoded as a string for query parameters.
        max_response_chars: Maximum response characters/bytes to read before truncating.
    """
    if "://" in path:
        raise ValueError("Pass only an MPD /api/ path, not an absolute URL")
    try:
        params = json.loads(params_json or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"params_json must be a JSON object string: {exc}") from exc
    if not isinstance(params, dict):
        raise ValueError("params_json must decode to a JSON object")
    return _fetch(path, params, max_response_chars=max_response_chars)


@mcp.tool()
def search_projects(
    investigator: str | None = None,
    projsym: str | None = None,
    projid: str | None = None,
    mpdsector: str | None = None,
    largecollab: str | None = None,
    panelsym: str | None = None,
    csv: bool = False,
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Fetch MPD projects/data sets, optionally filtered by project attributes."""
    return _fetch(
        "/api/projects",
        {
            "investigator": investigator,
            "projsym": projsym,
            "projid": projid,
            "mpdsector": mpdsector,
            "largecollab": largecollab,
            "panelsym": panelsym,
            "csv": csv,
        },
        max_response_chars=max_response_chars,
        force_format="csv" if csv else None,
    )


@mcp.tool()
def get_project_filter_values(filtername: str, max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS) -> dict[str, Any]:
    """Get allowed /api/projects filter values for mpdsector, largecollab, or panelsym."""
    allowed = {"mpdsector", "largecollab", "panelsym"}
    if filtername not in allowed:
        raise ValueError(f"filtername must be one of: {', '.join(sorted(allowed))}")
    return _fetch(f"/api/project_filters/{_segment(filtername)}", max_response_chars=max_response_chars)


@mcp.tool()
def get_project_dataset(
    projsym: str,
    as_json: bool = True,
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Return a project's full measured phenotype animal-value dataset.

    The MPD endpoint returns CSV by default. This tool requests JSON by default;
    set as_json=false to retrieve CSV. Project datasets can be very large.
    """
    params = {"json": as_json}
    return _fetch(
        f"/api/projects/{_segment(projsym)}/dataset",
        params,
        max_response_chars=max_response_chars,
        force_format=None if as_json else "csv",
    )


@mcp.tool()
def get_project_strains(projsym: str, max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS) -> dict[str, Any]:
    """List strains tested in an MPD project."""
    return _fetch(f"/api/projects/{_segment(projsym)}/strains", max_response_chars=max_response_chars)


@mcp.tool()
def get_project_publications(projsym: str, max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS) -> dict[str, Any]:
    """Fetch publications associated with an MPD project."""
    return _fetch(f"/api/projects/{_segment(projsym)}/publications", max_response_chars=max_response_chars)


@mcp.tool()
def get_project_markers(projsym: str, max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS) -> dict[str, Any]:
    """Fetch markers associated with an MPD QTL Archive project."""
    return _fetch(f"/api/projects/{_segment(projsym)}/markers", max_response_chars=max_response_chars)


@mcp.tool()
def search_investigators(
    name: str | None = None,
    csv: bool = False,
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Fetch contributing investigators; optionally filter by citation name."""
    return _fetch(
        "/api/investigators",
        {"name": name, "csv": csv},
        max_response_chars=max_response_chars,
        force_format="csv" if csv else None,
    )


@mcp.tool()
def get_animal_values(
    measnums: str,
    covariate: str | None = None,
    csv: bool = False,
    gxl_format1: bool = False,
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Fetch numeric individual animal phenotype data for one or more measure IDs.

    Args:
        measnums: A measure ID or comma-separated measure IDs, e.g. "2908,2909".
        covariate: Optional covariate numeric measure ID involving the same animals.
        csv: Request CSV instead of JSON.
        gxl_format1: With csv=true, request the documented GxL CSV layout.
    """
    return _fetch(
        f"/api/pheno/animalvals/{_segment(measnums, safe=',')}",
        {"covariate": covariate, "csv": csv, "gxl_format1": gxl_format1},
        max_response_chars=max_response_chars,
        force_format="csv" if csv else None,
    )


@mcp.tool()
def get_animal_values_series(
    measnum: str,
    csv: bool = False,
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Fetch numeric individual animal data for the measure series identified by measnum."""
    return _fetch(
        f"/api/pheno/animalvals/series/{_segment(measnum)}",
        {"csv": csv},
        max_response_chars=max_response_chars,
        force_format="csv" if csv else None,
    )


@mcp.tool()
def check_shared_animals(measnums: str, max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS) -> dict[str, Any]:
    """Check whether animal-granularity measure IDs could have animals in common.

    Args:
        measnums: Comma-separated measure IDs.
    """
    return _fetch(f"/api/pheno/shared_animals/{_segment(measnums, safe=',')}", max_response_chars=max_response_chars)


@mcp.tool()
def get_lsmeans(
    selector: str,
    csv: bool = False,
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Get model-adjusted least-square strain means for measure IDs or a project symbol."""
    return _fetch(
        f"/api/pheno/lsmeans/{_segment(selector, safe=',')}",
        {"csv": csv},
        max_response_chars=max_response_chars,
        force_format="csv" if csv else None,
    )


@mcp.tool()
def get_strainmeans(
    selector: str,
    csv: bool = False,
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Get unadjusted strain means for measure IDs or a project symbol."""
    return _fetch(
        f"/api/pheno/strainmeans/{_segment(selector, safe=',')}",
        {"csv": csv},
        max_response_chars=max_response_chars,
        force_format="csv" if csv else None,
    )


@mcp.tool()
def get_measure_info(selector: str, max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS) -> dict[str, Any]:
    """Get descriptions, units, and metadata for measures.

    Args:
        selector: Project symbol, one or more comma-separated measure IDs, or "all".
    """
    return _fetch(f"/api/pheno/measureinfo/{_segment(selector, safe=',')}", max_response_chars=max_response_chars)


@mcp.tool()
def get_series_info(measnum: str, max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS) -> dict[str, Any]:
    """Get metadata for a measure series identified by the first measure ID in the series."""
    return _fetch(f"/api/pheno/seriesinfo/{_segment(measnum)}", max_response_chars=max_response_chars)


@mcp.tool()
def get_measures_by_ontology(
    ont_term: str,
    this_term_only: bool = False,
    omit_baseline: bool = False,
    collapse_series: bool = False,
    csv: bool = False,
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Get MPD measures annotated to an MP, VT, or MA ontology term and descendants."""
    return _fetch(
        f"/api/pheno/measures_by_ontology/{_segment(ont_term, safe=':')}",
        {
            "this_term_only": this_term_only,
            "omit_baseline": omit_baseline,
            "collapse_series": collapse_series,
            "csv": csv,
        },
        max_response_chars=max_response_chars,
        force_format="csv" if csv else None,
    )


@mcp.tool()
def list_lims_procedures(max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS) -> dict[str, Any]:
    """List all JaxLIMS/KOMP procedures for which MPD has captured data."""
    return _fetch("/api/limsdata", max_response_chars=max_response_chars)


@mcp.tool()
def get_lims_fields(procedure: str, max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS) -> dict[str, Any]:
    """Get captured field names and PostgreSQL data types for a JaxLIMS procedure."""
    return _fetch(f"/api/limsdata/{_segment(procedure)}", max_response_chars=max_response_chars)


@mcp.tool()
def get_lims_measures(procedure: str = "all", max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS) -> dict[str, Any]:
    """Get accessioned MPD measures available for a JaxLIMS/KOMP procedure, or all."""
    return _fetch(f"/api/limsdata/measures/{_segment(procedure)}", max_response_chars=max_response_chars)


@mcp.tool()
def get_lims_data(
    procedure: str,
    parameters: str,
    alltime: bool = False,
    genotype_id: str | None = None,
    startdate: str | None = None,
    enddate: str | None = None,
    jrnum: str | None = None,
    gene: str | None = None,
    maxrows: str | None = None,
    newest_first: bool = False,
    wkomp_animal_attrs: bool = False,
    trait_colname: str | None = None,
    csv: bool = False,
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Get JaxLIMS individual animal data for a procedure and parameter(s).

    Args:
        procedure: Short procedure name such as "komp_ekg", or "any".
        parameters: "all", comma-separated parameter names, or comma-separated measure IDs.
        alltime: Retrieve all results regardless of datedue.
        genotype_id: Limit to one genotype ID.
        startdate: Exclusive datedue start date, YYYY-MM-DD; requires enddate.
        enddate: Exclusive datedue end date, YYYY-MM-DD; requires startdate.
        jrnum: Limit to a strain JR number.
        gene: Limit to a gene symbol.
        maxrows: Limit result rows; useful for testing.
        newest_first: Sort datedue newest first instead of oldest first.
        wkomp_animal_attrs: Include KOMP animal attributes such as env_exitreason.
        trait_colname: Rename phenotype value column, e.g. "value".
        csv: Request CSV instead of JSON.
    """
    _require_lims_criteria(
        alltime=alltime,
        genotype_id=genotype_id,
        startdate=startdate,
        enddate=enddate,
        jrnum=jrnum,
        gene=gene,
    )
    return _fetch(
        f"/api/limsdata/{_segment(procedure)}/{_segment(parameters, safe=',')}",
        {
            "alltime": alltime,
            "genotype_id": genotype_id,
            "startdate": startdate,
            "enddate": enddate,
            "jrnum": jrnum,
            "gene": gene,
            "maxrows": maxrows,
            "newest_first": newest_first,
            "wkomp_animal_attrs": wkomp_animal_attrs,
            "trait_colname": trait_colname,
            "csv": csv,
        },
        max_response_chars=max_response_chars,
        force_format="csv" if csv else None,
    )


@mcp.tool()
def search_komp_genotypes(
    genotype_id: str | None = None,
    gene: str | None = None,
    jr: str | None = None,
    desclike: str | None = None,
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Get info on KOMP strains/genotypes; optionally filter by ID, gene, JR, or description."""
    return _fetch(
        "/api/limsdata/komp_genotypes",
        {"id": genotype_id, "gene": gene, "jr": jr, "desclike": desclike},
        max_response_chars=max_response_chars,
    )


@mcp.tool()
def get_komp_effects(
    measnums: str,
    csv: bool = False,
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Get precomputed KOMP effect sizes for one or more measure IDs."""
    return _fetch(
        f"/api/limsdata/kompeff/{_segment(measnums, safe=',')}",
        {"csv": csv},
        max_response_chars=max_response_chars,
        force_format="csv" if csv else None,
    )


@mcp.tool()
def get_komp_effects_by_genotype(
    genotype_ids: str,
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Get precomputed effect sizes for all loaded KOMP measures for genotype IDs."""
    return _fetch(f"/api/limsdata/kompeff_by_genotype/{_segment(genotype_ids, safe=',')}", max_response_chars=max_response_chars)


@mcp.tool()
def get_snp_data(
    dataset: str,
    region: str,
    strains: str,
    indels: bool = False,
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Retrieve rows from an MPD SNP dataset as CSV.

    Args:
        dataset: SNP dataset name, e.g. "UCLA1", "UNC-MMUGA2", or "Sanger4".
        region: Genomic region, e.g. "3:44-47", "Abcd3", "3:all", or "all".
        strains: Comma-separated MPD strain IDs or "all".
        indels: For Sanger4 retrievals, include indels.
    """
    return _fetch(
        "/api/snpdata",
        {"dataset": dataset, "region": region, "strains": strains, "indels": indels},
        max_response_chars=max_response_chars,
        force_format="csv",
    )


@mcp.tool()
def get_gene_info(sym: str, max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS) -> dict[str, Any]:
    """Get MGI base-pair coordinates and attributes for a mouse gene/marker symbol."""
    return _fetch(f"/api/geneinfo/{_segment(sym)}", max_response_chars=max_response_chars)


@mcp.tool()
def get_strain_info(
    name: str | None = None,
    stocknum: str | None = None,
    mginum: str | None = None,
    max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS,
) -> dict[str, Any]:
    """Validate mouse strain nomenclature and fetch JAX/MPD strain info.

    Provide exactly one of name, stocknum, or mginum.
    """
    _require_exactly_one(name=name, stocknum=stocknum, mginum=mginum)
    return _fetch(
        "/api/straininfo",
        {"name": name, "stocknum": stocknum, "mginum": mginum},
        max_response_chars=max_response_chars,
    )


@mcp.tool()
def generate_uuids(n_ids: int = 1, max_response_chars: int = DEFAULT_MAX_RESPONSE_CHARS) -> dict[str, Any]:
    """Generate one or more TCI JMUS 36-character unique identifiers."""
    if n_ids < 1:
        raise ValueError("n_ids must be >= 1")
    if n_ids > 1000:
        raise ValueError("n_ids is capped at 1000 for MCP use")
    return _fetch("/api/generate_uuids", {"n_ids": n_ids}, max_response_chars=max_response_chars)


def main() -> None:
    """Run the MCP server over stdio."""
    mcp.run()


if __name__ == "__main__":
    main()
