# Jackson Laboratory Mouse Phenome Database MCP Server

MCP server for the Jackson Laboratory Mouse Phenome Database (MPD) API.

- MPD API documentation: <https://phenome.jax.org/about/api>
- API base URL: <https://phenome.jax.org>
- Transport: stdio (default `FastMCP` server)

## Install / run

From this directory:

```bash
uv sync
uv run jax-mpd-mcp
```

Example MCP client configuration:

```json
{
  "mcpServers": {
    "jax-mpd": {
      "command": "uv",
      "args": [
        "--directory",
        "/absolute/path/to/biomed-mcps/databases/genetics/jax-mpd-mcp",
        "run",
        "jax-mpd-mcp"
      ]
    }
  }
}
```

## Environment variables

- `MPD_BASE_URL` (default: `https://phenome.jax.org`)
- `MPD_TIMEOUT_SECONDS` (default: `60`)
- `MPD_MAX_RESPONSE_CHARS` (default: `200000`)
- `MPD_ABSOLUTE_MAX_RESPONSE_CHARS` (default: `10000000`)

Large MPD endpoints (project datasets, animal values, SNP data, and some KOMP data) can return very large payloads. Tools therefore accept `max_response_chars`; truncated responses include `"truncated": true`.

## Tools

### Generic

- `mpd_api_get` - call any documented read-only `/api/` GET endpoint with JSON-encoded query params.

### Projects and datasets

- `search_projects`
- `get_project_filter_values`
- `get_project_dataset`
- `get_project_strains`
- `get_project_publications`
- `get_project_markers`
- `search_investigators`

### Phenotype measured data

- `get_animal_values`
- `get_animal_values_series`
- `check_shared_animals`
- `get_lsmeans`
- `get_strainmeans`

### Phenotype metadata and annotations

- `get_measure_info`
- `get_series_info`
- `get_measures_by_ontology`

### KOMP / JaxLIMS

- `list_lims_procedures`
- `get_lims_fields`
- `get_lims_measures`
- `get_lims_data`
- `search_komp_genotypes`
- `get_komp_effects`
- `get_komp_effects_by_genotype`

### SNPs, genes, and strains

- `get_snp_data`
- `get_gene_info`
- `get_strain_info`
- `generate_uuids`

## Example tool inputs

```json
{ "projsym": "Gould2" }
```
for `search_projects`.

```json
{ "selector": "2908,2909" }
```
for `get_measure_info`, `get_lsmeans`, or `get_strainmeans`.

```json
{ "name": "DBA/2J" }
```
for `get_strain_info`.

```json
{ "dataset": "UCLA1", "region": "3:44-47", "strains": "all" }
```
for `get_snp_data`.

## Notes

MPD Terms of Use apply to API use. See the upstream documentation and terms linked from the MPD API page.
