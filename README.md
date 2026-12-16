# Fuel Atlas

A US driving route planner built with Django 6.1.4 and Django REST Framework 3.18.3. The API chooses fuel stops and calculates how much to buy at each one. The response includes a GeoJSON line and a link to an interactive Leaflet map.

![Chicago to Dallas with three recommended fuel stops](docs/route.png)

## Run locally

Use Python 3.14. All reference files are included. No database, migrations, API credentials or background jobs are required.

```sh
git clone https://github.com/hetdev/fuel-atlas.git
cd fuel-atlas
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python manage.py test
python manage.py runserver
```

Open the [route planner](http://127.0.0.1:8000/) or [Chicago to Dallas](http://127.0.0.1:8000/map/?start=Chicago%2C+IL&finish=Dallas%2C+TX). Uncached routes require internet access. The browser loads Leaflet, the Overpass typeface and map tiles separately.

If street tiles fail to load, the viewer switches to a local **State map** with [Natural Earth boundaries](https://www.naturalearthdata.com/downloads/110m-cultural-vectors/110m-admin-1-states-provinces/). You can also select it in the upper right if a network displays blocked images. Both layers show the same route and stops. Only the map page shares its origin with the [OpenStreetMap tile service](https://operations.osmfoundation.org/policies/tiles/), keeping the trip parameters out of the referrer.

## API

The public [DRF view](planner/views.py) serves JSON. Its [query serializer](planner/serializers.py) resolves the two locations and rejects invalid trips before routing. The map and local state boundaries remain regular Django views.

`GET /api/route/` takes two required query parameters, `start` and `finish`. Both accept US places by name, street addresses, a city with its state, or a five-digit ZIP. The map offers suggestions as you type. For a free-text request without a selection, the API uses the top US match. An optional `initial_range` gives the fuel at the start in miles of range. It defaults to 500, a full tank, and cannot be higher.

`GET /api/places/?q=Dolphin%20Mall` returns a list of suggestions with `label` and `token`. To use a selected suggestion, send its label as `start` or `finish` and its token as `start_token` or `finish_token`. You can select either endpoint independently. The returned `map_url` preserves both choices and any `initial_range`. The first start saves a random signing key in `data/.cache/secret_key`, so these links keep working after a restart. Set `DJANGO_SECRET_KEY` when several processes serve the site.

The offline city and ZIP catalog handles exact entries first. Other inputs use [Photon](https://github.com/komoot/photon), a geocoder based on OpenStreetMap, with a US country filter. When the text after the last comma is not a US state or ZIP, Photon is searched without that filter. If its best match is outside the US, as for `Toronto, Ontario`, the place is rejected instead of being replaced by a similar US name. The map waits for a pause in typing before searching. Search results are cached and autocomplete requests are limited per client. Selected suggestions require zero extra geocoding calls during route planning. Submitting free text directly can require up to two cached-or-live geocoding lookups. This is separate from the OSRM routing call budget. Use the public Photon demo for light traffic or set `PHOTON_URL` to your own instance.

```sh
curl --get 'http://127.0.0.1:8000/api/route/' \
  --data-urlencode 'start=Chicago, IL' \
  --data-urlencode 'finish=Dallas, TX'
```

For a short trip, try [Austin to Houston](http://127.0.0.1:8000/api/route/?start=Austin%2C+TX&finish=Houston%2C+TX). For a longer route, try [New York to Los Angeles](http://127.0.0.1:8000/api/route/?start=New+York%2C+NY&finish=Los+Angeles%2C+CA). To start with a partly empty tank, try [Austin to Houston with 100 miles of range](http://127.0.0.1:8000/api/route/?start=Austin%2C+TX&finish=Houston%2C+TX&initial_range=100).

### Reading the result

The screenshot shows the Chicago–Dallas example, which covers **965.995 miles** and uses **96.59955 gallons**. Live routing and future data refreshes can change the result. The truck starts with a full 50-gallon tank unless `initial_range` says otherwise, and travels 10 miles per gallon.

| Field | Meaning | Example |
| --- | --- | --- |
| `spent_at_stops_usd` | Sum of purchases made during the trip | 137.46 |
| `initial_fuel_estimate.cost_usd` | Estimated value of fuel consumed from the initial tank | 179.95 |
| `total_fuel_cost_usd` | Cost of all fuel consumed, including the initial estimate | 317.41 |
| `stops` | Ordered purchases, with OPIS ID, address, price, mile, gallons, cost and fuel levels | 3 stops |
| `geometry` | Simplified GeoJSON LineString in longitude, latitude order | Route through all waypoints |
| `map_url` | Absolute URL on the same server | Open in a browser |

The initial estimate uses the closest matched station by straight-line distance from the start. The response includes that distance, price and OPIS ID so the estimate can be evaluated in areas with sparse coverage. Only the amount consumed from the starting tank is counted. Trips no longer than the starting range have zero purchases on the road. Each purchase is rounded to cents with decimal half-up rounding before summing. Quantities are displayed to five decimal places.

Trip validation and routing errors have the form `{"error":{"code":"invalid_location","message":"..."}}`. DRF returns its standard `detail` field for unsupported methods (405) and unacceptable response formats (406).

| HTTP | Code | Cause |
| --- | --- | --- |
| 400 | `invalid_location`, `same_location` | Missing, unknown or identical endpoints |
| 400 | `invalid_range` | `initial_range` is not a number above 0 and up to 500 |
| 422 | `no_route` | OSRM could not connect the points |
| 422 | `insufficient_coverage` | No feasible plan found with the available stations and search limits |
| 502 | `routing_unavailable`, `geocoding_unavailable` | The routing or search service failed |

## How planning works

1. [Resolve endpoints](planner/serializers.py) from signed suggestions, the local GeoNames catalog, or Photon search. ZIP coordinates approximate postal areas. City coordinates use the median longitude and latitude of their ZIPs.
2. [Get a driving route](planner/routing.py) from the free [OSRM service hosted by FOSSGIS](https://routing.openstreetmap.de/about.html). Short trips finish here.
3. [Find candidates](planner/geometry.py) using a Shapely spatial index over full-resolution route segments. Project each nearby station onto its closest segment, use a local latitude correction and scale cumulative distance to OSRM mileage. Keep stations within three miles of the route.
4. [Select stops](planner/optimizer.py) using dynamic programming. Each transition includes the estimated distance back to the route and out to the next station. Between consecutive purchases, an optimal solution can leave the first station full or reach the next one empty. Otherwise fuel can shift to the cheaper station until one of those limits is reached. The algorithm tracks these arrival states and can skip stations entirely.
5. [Verify the itinerary](planner/service.py) with one OSRM request containing all selected waypoints. If an exit makes a leg exceed 500 miles, try a different selection with a 25-mile planning margin. A plan is returned only if every actual road leg fits the tank and the first one fits the starting fuel.
6. Recalculate quantities on the verified itinerary. Buy enough to reach the first cheaper stop, the destination or the tank limit, accounting for remaining fuel. The final quantities minimize purchase cost for that itinerary. Stop selection uses estimated detours on one corridor, so a different road or an unmatched station could be cheaper.

The model allows reaching a station with zero fuel. It assumes no reserve, time penalty or toll costs. OSRM uses a car profile and does not check commercial vehicle restrictions.

## Routing calls and performance

| Case | OSRM requests |
| --- | ---: |
| Invalid input or cached plan | 0 |
| Up to 500 miles from a full tank | 1 |
| Longer trip with verified stops | 2 |
| Different plan needed after leg verification | 3 maximum |

Successful results are cached for one hour per process. Check the `X-Route-Cache` response header for `HIT` or `MISS`. A local Newman run measured about 2.2 seconds for an uncached Chicago–Dallas trip and 4 ms on repeat. Network times vary. The HTML map requests the same plan and normally gets a cache hit.

Use the public service for light, single-process demonstrations. Calls are spaced at least a second apart in this process to respect the provider's [usage policy](https://routing.openstreetmap.de/about.html). For heavier workloads, set `OSRM_URL` to your own OSRM base URL and configure a shared cache. The default Django host list allows localhost only. `DJANGO_ALLOWED_HOSTS`, `DJANGO_NUM_PROXIES`, `DJANGO_SECRET_KEY` and `DJANGO_DEBUG` can be set through the environment. `DJANGO_NUM_PROXIES` defaults to `0` so throttling keys on `REMOTE_ADDR`; set it to the exact number of trusted reverse proxies in front of Django when deployed behind a proxy.

## Data and coverage

The planner reads the CSV in memory once per process. All original rows remain in the repository. The following counts describe the bundled snapshot.

| Group | Price rows | Distinct OPIS IDs |
| --- | ---: | ---: |
| US, matched by store number | 2,518 | 2,055 |
| US, matched by a single branch in the city | 359 | 301 |
| US, OSM branch reference | 210 | 188 |
| US, OSM name and city | 117 | 101 |
| US, OSM name near the city | 285 | 267 |
| US, multiple candidate locations | 511 | 463 |
| US, conflicting identifiers | 69 | 58 |
| US, no matching feature | 3,462 | 3,193 |
| Canada, outside the service area | 620 | 112 |
| Total | 8,151 | 6,738 |

Of 6,626 US identifiers, 2,912 have a coordinate match. Three pairs share coordinates, leaving **2,909 candidate locations** before filtering for a trip. The other 3,714 US identifiers are reported for review and are excluded from route planning. These matches are estimates. The original CSV provides no GPS coordinates for independent verification.

- [Assessment CSV](fuel-prices-for-be-assessment.csv) supplies all prices. It contains 8,151 records including Canadian locations and repeated IDs. There are no timestamps or coordinates. The lowest listed price at each matched location is used as the available offer. Prices are a snapshot.
- [All The Places](https://github.com/alltheplaces/alltheplaces/blob/master/API.md) provides branch coordinates for 12 chains or chain groups. The [matching script](scripts/match_stores.py) uses US branches, chain, state and store number, or a unique branch in the city when no comparable branch ID is available. The [crosswalk](data/stores.csv) has 2,356 OPIS IDs and 2,353 distinct points. The `match` field distinguishes `store_number` from the less certain `unique_city`. The OSM pass below considers all remaining US identifiers, including chains outside this list. Coverage is particularly limited in California. A 422 can occur even when other real-world gas stations exist.
- [GeoNames US postal codes](https://download.geonames.org/export/zip/US.zip) are included under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Routing and tiles use [© OpenStreetMap contributors](https://www.openstreetmap.org/copyright). Routes use [OSRM](https://project-osrm.org/), the map uses [Leaflet](https://leafletjs.com/) and the interface is set in [Overpass](https://overpassfont.org/).

To rebuild the optional crosswalk from the pinned All The Places snapshot, run `python scripts/match_stores.py /tmp/fuel-atlas-branches`. This downloads public branch files to that directory and rewrites `data/stores.csv`. Restart the server after data changes.

## Geocode missing stations

The [management command](planner/management/commands/geocode_stations.py) processes the full CSV by OPIS ID, so repeated price observations do not trigger extra lookups. The repository already contains the [additional coordinates](data/osm-stores.csv). Running the command is optional.

```sh
python manage.py geocode_stations --dry-run
python manage.py geocode_stations
```

On the first run, the command downloads fuel nodes and building centroids in pages from the [OpenStreetMap amenities](https://services6.arcgis.com/Do88DoK2xjTUCXd1/arcgis/rest/services/OSM_NA_Amenities/FeatureServer/0) and [buildings](https://services6.arcgis.com/Do88DoK2xjTUCXd1/arcgis/rest/services/OSM_NA_Buildings/FeatureServer/0) layers hosted by Esri for North America. It never uploads the prices or station names. These requests happen during preparation only. The API reads coordinates locally.

- The extract is cached at `data/.cache/osm-fuel.json`. Use `--refresh` to download a new snapshot and check still-unresolved IDs. Previously matched IDs stay intact.
- Use `--input path/to/fuel.json` to work offline with an Overpass JSON export containing `amenity=fuel` elements, coordinates for nodes and `center` for ways and relations. Include all nearby branches so the matcher can detect ambiguous cases.
- Both runs write `reports/station-coverage.csv`, one row per OPIS ID, with the source row count, outcome, coordinates and available OSM references. Change the path with `--report`. A dry run leaves the planner's coordinate files untouched. Restart Django after adding stations to clear the in-memory catalogs and route cache.

The [matcher](planner/osm.py) requires a normalized name, brand or operator in the same state. Missing state tags are approximated with the bundled state boundaries. If both store numbers are available they must agree. City tags must agree when present. A reference match (`osm_ref`) takes precedence over weaker candidates. Otherwise a single matching name in the city (`osm_city`) is accepted. A 20-mile check against the city center limits these matches when that center is available. If OSM lacks the city and a comparable store number, the matching name must be unique within five miles of the city center (`osm_nearby`). The planner always uses the OSM feature coordinates, never a city center as a fuel stop.

The map labels inferred matches as approximate. The API includes `match` and, for OSM matches, `osm_id`. Review the feature at `https://www.openstreetmap.org/<osm_id>`. A feature with no matching branch number might be a different branch. The report distinguishes `ambiguous`, `conflict`, `unmatched` and `outside_us`. None of those rows are routed.

The OSM-derived coordinate file is © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), available under the [Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/). Prices remain sourced exclusively from the assessment CSV.

## Verification

`python manage.py test` runs the offline suite, including 80 routes checked against an exhaustive search with a full and with a partial starting tank, tank boundaries, route projection, retry limits, caching, error handling and cost calculations.

Import the [Postman collection](postman/FuelAtlas.postman_collection.json) and run it in order against the local server. The four requests cover a long trip, a cache hit, a short trip and an invalid US location. With Node.js installed the same checks can run from a terminal.

```sh
npx --yes newman@6 run postman/FuelAtlas.postman_collection.json
```
