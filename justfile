# Glass dash dev commands. Needs: just, Python 3.11+, Node 18+.
# On a Mac: brew install just python@3.12 node

venv := justfile_directory() / ".venv"
py := venv / "bin" / "python"

# Create .venv with Python 3.11+, install backend + frontend deps
setup:
    #!/usr/bin/env bash
    set -euo pipefail
    found=""
    for c in python3.13 python3.12 python3.11 python3; do
      if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
        found="$(command -v "$c")"; break
      fi
    done
    if [ -z "$found" ]; then
      echo "error: need Python 3.11 or newer; found: $(python3 --version 2>&1 || echo none)" >&2
      echo "       on a Mac: brew install python@3.12, then re-run: just setup" >&2
      exit 1
    fi
    if [ -x "{{py}}" ] && ! "{{py}}" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
      echo "removing old .venv (Python too old)"; rm -rf "{{venv}}"
    fi
    [ -x "{{py}}" ] || { echo "creating .venv with $("$found" --version)"; "$found" -m venv "{{venv}}"; }
    "{{py}}" -m pip install -q --upgrade pip
    "{{py}}" -m pip install -q -e './backend[dev]'
    if ! command -v npm >/dev/null 2>&1; then
      echo "error: npm not found; on a Mac: brew install node, then re-run: just setup" >&2
      exit 1
    fi
    (cd frontend && npm install --no-fund --no-audit)
    echo "setup done. next: 'just sim' in one terminal, 'just dev' in another"

[private]
check-venv:
    @test -x "{{py}}" || { echo "error: no .venv yet; run: just setup" >&2; exit 1; }

# Backend with fake ECUs + fake GPS on :8000. Extra args pass through, e.g. just sim --scenario overheat
# Pick a route: just sim --route sea_to_sky (list: ls sim/tracks)
sim *args: check-venv
    cd backend && "{{py}}" -m dashd --source sim {{args}}

# Frontend with hot reload on :5173 (proxies /api and /ws to :8000)
dev:
    cd frontend && npm run dev

# UI only, fake data generated in the browser
mock:
    @echo "open http://localhost:5173/?mock=1"
    cd frontend && npm run dev

# Backend tests + TypeScript check
test: check-venv
    cd backend && "{{py}}" -m pytest -q
    cd frontend && npx tsc --noEmit

# Check every vehicle profile in vehicles/ (CI runs this on pull requests)
vehicles-check: check-venv
    cd backend && "{{py}}" -m dashd.vehicles

# Build the UI so dashd serves it on :8000
build:
    cd frontend && npm run build

[private]
check-pmtiles:
    @command -v pmtiles >/dev/null || { echo "error: needs the pmtiles CLI; on a Mac: brew install pmtiles" >&2; exit 1; }

# Map regions are short ids like bc, ab, wa. Default: bc. Add more in tools/regions.py.
# List the regions the offline map and navigation can be built for
regions:
    @python3 tools/regions.py list

# Show how big the offline street map for these regions would be, without downloading: just map-size bc ab
map-size +regions="bc": check-pmtiles
    #!/usr/bin/env bash
    set -euo pipefail
    python3 tools/regions.py check {{regions}} >/dev/null
    b="${PMTILES_BUILD:-$(python3 -c 'import datetime as d; print((d.date.today()-d.timedelta(days=2)).strftime("%Y%m%d"))')}"
    tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
    python3 tools/regions.py geojson {{regions}} >"$tmp/region.geojson"
    pmtiles extract "https://build.protomaps.com/$b.pmtiles" "$tmp/dry.pmtiles" --region="$tmp/region.geojson" --dry-run

# Writes data/maps/offline.pmtiles. PMTILES_BUILD=YYYYMMDD picks a Protomaps build (default: 2 days ago).
# Download the offline street map (OpenStreetMap via Protomaps) for one or more regions: just map bc ab
map +regions="bc": check-pmtiles
    #!/usr/bin/env bash
    set -euo pipefail
    ids="$(python3 tools/regions.py check {{regions}})"
    b="${PMTILES_BUILD:-$(python3 -c 'import datetime as d; print((d.date.today()-d.timedelta(days=2)).strftime("%Y%m%d"))')}"
    mkdir -p data/maps
    python3 tools/regions.py geojson $ids >data/maps/region.geojson
    echo "extracting: $ids, from Protomaps build $b"
    pmtiles extract "https://build.protomaps.com/$b.pmtiles" data/maps/offline.pmtiles.part --region=data/maps/region.geojson
    mv data/maps/offline.pmtiles.part data/maps/offline.pmtiles
    echo "$ids" >data/maps/regions.txt
    rm -f data/maps/bc.pmtiles   # the old single-region file, replaced by offline.pmtiles
    ls -lh data/maps/offline.pmtiles

# Old name, kept so existing notes work: same as `just map bc`
map-bc:
    just map bc

# Download map label fonts and icons to data/map-assets (needed for street names)
map-assets:
    #!/usr/bin/env bash
    set -euo pipefail
    tmp=$(mktemp -d)
    curl -fL https://github.com/protomaps/basemaps-assets/archive/refs/heads/main.zip -o "$tmp/a.zip"
    unzip -q "$tmp/a.zip" -d "$tmp"
    mkdir -p data/map-assets
    rm -rf data/map-assets/fonts data/map-assets/sprites
    cp -R "$tmp/basemaps-assets-main/fonts" "$tmp/basemaps-assets-main/sprites" data/map-assets/
    rm -rf "$tmp"
    du -sh data/map-assets

# Make a sim route along real roads, e.g. just route sea_to_sky "Horseshoe Bay, BC" "Whistler, BC" (needs internet)
[positional-arguments]
route name start end *via: check-venv
    "{{py}}" tools/make_route.py "$@"

# Fetch the preset BC sim routes (needs internet, about 10 s)
route-presets: check-venv
    "{{py}}" tools/make_route.py hwy1_langley_abbotsford "49.1427,-122.6713" "49.0545,-122.2580"
    "{{py}}" tools/make_route.py hwy1_abbotsford_vancouver "Abbotsford, BC" "Canada Place, Vancouver, BC"
    "{{py}}" tools/make_route.py sea_to_sky "Horseshoe Bay, West Vancouver, BC" "Whistler Village, BC"
    "{{py}}" tools/make_route.py fraser_canyon "Hope, BC" "Lytton, BC"

# Install the offline navigation engine (Valhalla routing + OSM tools; Python 3.12+, about 60 MB)
nav-setup: check-venv
    "{{py}}" -m pip install -q -e './backend[dev,nav]'
    @echo "nav engine installed. next: just nav-data"

# Downloads each region from OpenStreetMap (BC is about 1.25 GB) into data/nav/osm/ and keeps it;
# NAV_REFRESH=1 just nav-data bc ab fetches fresh copies. Two or more regions are merged first (needs: brew install osmium-tool).
# Takes roughly 15-40 min per region on a Mac and a few GB of RAM; re-run to refresh the map data.
# Build offline routing + place search into data/nav for one or more regions: just nav-data bc ab
nav-data +regions="bc": nav-setup
    #!/usr/bin/env bash
    set -euo pipefail
    ids="$(python3 tools/regions.py check {{regions}})"
    mkdir -p data/nav/osm
    # An earlier BC-only build kept its download here; reuse it rather than fetch 1.25 GB again.
    [ -f data/nav/bc.osm.pbf ] && [ ! -f data/nav/osm/bc.osm.pbf ] && mv data/nav/bc.osm.pbf data/nav/osm/bc.osm.pbf
    files=()
    while read -r id url; do
      f="data/nav/osm/$id.osm.pbf"
      if [ -f "$f" ] && [ -z "${NAV_REFRESH:-}" ]; then
        echo "$id: using the copy downloaded $(date -r "$f" +%Y-%m-%d) (NAV_REFRESH=1 to fetch a fresh one)"
      else
        echo "downloading $id"
        curl -L --fail -o "$f.part" "$url" && mv "$f.part" "$f"
      fi
      files+=("data/nav/osm/$id.osm.pbf")
    done < <(python3 tools/regions.py pbf-urls $ids)
    if [ "${#files[@]}" -gt 1 ]; then
      command -v osmium >/dev/null || { echo "error: merging regions needs osmium-tool; on a Mac: brew install osmium-tool" >&2; exit 1; }
      echo "merging ${#files[@]} regions"
      osmium merge "${files[@]}" -o data/nav/osm/merged.osm.pbf --overwrite
      pbf=data/nav/osm/merged.osm.pbf
    else
      pbf="${files[0]}"
    fi
    (cd backend && "{{py}}" -m dashd.nav.build "../$pbf" ../data/nav --elevation ../data/elevation)
    rm -f data/nav/osm/merged.osm.pbf
    echo "$ids" >data/nav/regions.txt
    du -sh data/nav/tiles.tar data/nav/places.db

# Elevation for grade warnings and hill-aware truck routing (run before nav-data, then nav-data again).
# Downloads 30 m SRTM tiles for southern BC (~770 MB, kept on the Mac in data/elevation) and makes
# 90 m copies for the Pi in data/nav/dem (~75 MB). Widen with: just nav-elevation 48.2,-139,60,-114
# (south,west,north,east; BC + Alberta: just nav-elevation 48.2,-139,60,-110)
nav-elevation bbox="48.2,-126,51.5,-114": check-venv
    cd backend && "{{py}}" -m dashd.nav.elevation --bbox {{bbox}} ../data/elevation ../data/nav/dem

# HTTPS for the dash: the iPad only lets a page use the microphone over HTTPS.
# Needs mkcert (brew install mkcert). Re-run if the Mac's name changes. Then restart dashd.
https-cert:
    #!/usr/bin/env bash
    set -euo pipefail
    command -v mkcert >/dev/null || { echo "error: install mkcert first: brew install mkcert" >&2; exit 1; }
    mkcert -install
    mkdir -p data/tls
    host="$(scutil --get LocalHostName 2>/dev/null || hostname -s).local"
    ips="$(ipconfig getifaddr en0 2>/dev/null || true) $(ipconfig getifaddr en1 2>/dev/null || true)"
    mkcert -cert-file data/tls/cert.pem -key-file data/tls/key.pem "$host" localhost 127.0.0.1 $ips
    cp "$(mkcert -CAROOT)/rootCA.pem" data/tls/glassdash-ca.crt   # the public CA cert only, never rootCA-key.pem
    echo
    echo "Done. Restart dashd, then on the iPad:"
    echo "  1. Safari: open https://$host:8000/glassdash-ca.crt and allow the download"
    echo "  2. Settings > General > VPN & Device Management: install the profile"
    echo "  3. Settings > General > About > Certificate Trust Settings: turn on full trust for mkcert"
    echo "  4. Open the dash at https://$host:8000 (or :5173 with just dev)"

# Copy the repo plus the map/nav data to the Pi (then on the Pi: cd glassdash && sudo ./pi/setup.sh).
# Skips the venv, node_modules, the 1.25 GB OSM download and the Mac's HTTPS certificate.
pi-push host="pi@glassdash.local":
    #!/usr/bin/env bash
    set -euo pipefail
    # The Pi keeps two copies of the map data (~/glassdash/data, then /var/lib/glassdash after setup.sh).
    need=$(python3 -c 'import os; print(sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk("data") if "/tls" not in r and "/osm" not in r and "/elevation" not in r for f in fs if not f.endswith(".osm.pbf")) // 1024)')
    free=$(ssh "{{host}}" "df -Pk ~ | awk 'NR==2 {print \$4}'" 2>/dev/null || echo "")
    if [ -n "$free" ] && [ "$free" -lt $((need * 2 + 4 * 1024 * 1024)) ]; then
      echo "warning: the Pi has $((free / 1024)) MB free; the map/nav data here is $((need / 1024)) MB and the Pi keeps it twice" >&2
      echo "         plus 4 GB headroom. Free space first, or build fewer regions." >&2
      read -r -p "push anyway? [y/N] " ok; [ "$ok" = y ] || exit 1
    fi
    rsync -av --exclude .git/ --exclude .venv/ --exclude frontend/node_modules/ --exclude frontend/dist/ \
      --exclude 'data/nav/*.osm.pbf' --exclude data/nav/osm/ --exclude data/elevation/ --exclude data/tls/ --exclude 'data/trips*.db*' ./ "{{host}}:glassdash/"
