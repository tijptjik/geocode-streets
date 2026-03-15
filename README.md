# geocode-streets

Small `uv`-managed CLI for geocoding street names from a headered CSV file via
the Overpass API.

The current default assumes Hong Kong street data and prioritizes `name:en=*`
and `name:zh=*` exact matches. That is usually smarter than querying the raw
bilingual input string because OpenStreetMap road names in Hong Kong often use:

- `name=燕安街 Yin On Street`
- `name:en=Yin On Street`
- `name:zh=燕安街`

The script:

- reads a CSV with headers
- defaults to the `STREET_OSM` field, which should contain the OSM-style street
  name
- queries Overpass for matching `way["highway"]` features inside Hong Kong
- scores matches by tag quality
- returns a midpoint that lies on the chosen way geometry
- prints progress to stderr for each row as it starts and completes
- rewrites the output JSON after each processed row so interim results are visible

## Usage

```bash
UV_CACHE_DIR=.uv-cache uv run geocode-streets --input data/input.csv --output data/geocoded.json
```

If you omit flags, the CLI now defaults to `data/input.csv`, `data/geocoded.json`,
and `STREET_OSM`.

Exports are timestamped on write. For example, `--output data/geocoded.json`
produces a file like `data/geocoded-20260315-163045.json`.

Use `--skip N` to skip the first `N` data rows. For example, `--skip 4`
starts processing at row 5.

In `fish`, keep the command on one line or use `\` for line continuation. This
works:

```fish
UV_CACHE_DIR=.uv-cache uv run --no-sync python3 -m geocode_streets.cli --output data/geocoded.json --pretty
```

Resume partway through the file:

```fish
UV_CACHE_DIR=.uv-cache uv run --no-sync python3 -m geocode_streets.cli --skip 4 --output data/geocoded.json --pretty
```

Example progress output:

```text
[1/300] 鹿祥路 Luk Cheung Road -> starting
[1/300] 鹿祥路 Luk Cheung Road -> ok
```

While the run is in progress, the timestamped export file remains valid JSON and
contains every completed row so far.

## Notes

- The midpoint is computed along the chosen line geometry, not from a bounding
  box centroid.
- Streets often consist of multiple OSM ways. This first version picks the
  best-scoring way and breaks ties by longest geometry.
- For a 300-street run, keep the default rate limit or increase it to avoid
  hammering public Overpass instances.
