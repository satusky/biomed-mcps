# IMPC MCP Server

MCP server for the International Mouse Phenotyping Consortium (IMPC) programmatic data access service.

- IMPC programmatic access docs: <https://www.mousephenotype.org/help/programmatic-data-access/>
- Solr API base URL: <https://www.ebi.ac.uk/mi/impc/solr>
- Solr field docs: <https://www.ebi.ac.uk/mi/impc/solrdoc/>
- Transport: stdio via `FastMCP`

## Install / run

From this directory:

```bash
uv sync
uv run impc-mcp
```

Example MCP client configuration:

```json
{
  "mcpServers": {
    "impc": {
      "command": "uv",
      "args": [
        "--directory",
        "/absolute/path/to/biomed-mcps/databases/genetics/impc-mcp",
        "run",
        "impc-mcp"
      ]
    }
  }
}
```

## Environment variables

- `IMPC_SOLR_BASE_URL` default: `https://www.ebi.ac.uk/mi/impc/solr`
- `IMPC_SOLRDOC_BASE_URL` default: `https://www.ebi.ac.uk/mi/impc/solrdoc`
- `IMPC_TIMEOUT_SECONDS` default: `60`
- `IMPC_MAX_RESPONSE_CHARS` default: `200000`
- `IMPC_ABSOLUTE_MAX_RESPONSE_CHARS` default: `10000000`
- `IMPC_MAX_ROWS` default: `100000`

Large Solr queries can return very large payloads. Tools accept `max_response_chars`; truncated responses include `"truncated": true`. Prefer paging with `rows` and `start`.

## Solr cores

The server exposes these documented IMPC Solr cores:

- `experiment` - raw individual-specimen measurements
- `statistical-result` - statistical analyses, p-values, effect sizes, and calls
- `genotype-phenotype` - significant genotype-to-phenotype associations
- `phenodigm` - disease-model association scores
- `impc_images` - image metadata and download URLs
- `gene` - gene-centric summaries
- `mp` - Mammalian Phenotype ontology metadata
- `pipeline` - IMPReSS pipelines/procedures/parameters
- `product` - mouse production/ordering products

## Tools

### Discovery and generic access

- `list_cores` - list supported cores and documentation URLs
- `get_core_field_docs` - fetch parsed field names/types/descriptions for a core
- `query_solr` - arbitrary Solr query against a supported core

### Domain-specific searches

- `search_genes`
- `search_raw_experiments`
- `search_statistical_results`
- `search_phenotype_calls`
- `search_phenodigm_results`
- `search_images`
- `search_mp_terms`
- `search_pipeline_parameters`
- `search_products`

## Example tool inputs

Find phenotype calls for a gene:

```json
{ "marker_symbol": "Car4", "rows": 20 }
```

for `search_phenotype_calls`.

Find raw experimental observations for a gene:

```json
{ "gene_symbol": "Car4", "rows": 20 }
```

for `search_raw_experiments`.

Find statistical results for an ECG parameter:

```json
{ "parameter_stable_id": "IMPC_ECG_004_001", "rows": 20 }
```

for `search_statistical_results`.

Find Phenodigm disease-model scores for Sod1:

```json
{ "marker_id": "MGI:98351", "rows": 20 }
```

for `search_phenodigm_results`.

Run a generic Solr query:

```json
{
  "core": "genotype-phenotype",
  "q": "marker_symbol:Car4",
  "rows": 20,
  "fields": "marker_symbol,mp_term_name,zygosity,sex",
  "wt": "csv"
}
```

## Notes

IMPC data is freely available under the terms linked by the IMPC site. The API uses Apache Solr query syntax, so fielded queries, `fq`, `fl`, `sort`, `rows`, and `start` work as documented by Solr and the IMPC help pages.
