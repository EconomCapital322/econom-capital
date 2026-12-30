FROM node:22-bookworm-slim AS node

FROM node AS curves-ui
WORKDIR /app/curves-ui
COPY curves-module/frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY curves-module/frontend/ ./
RUN npm run build:embedded

FROM python:3.12-slim-bookworm AS build
RUN apt-get update && apt-get install -y --no-install-recommends cmake g++ make \
    && rm -rf /var/lib/apt/lists/*
# Compile with the same decimal arithmetic as CPython. Link mpdecimal statically.
RUN --mount=type=bind,source=calculator,target=/src \
    --mount=type=bind,source=factor-analysis/requirements.txt,target=/tmp/requirements.txt \
    python -m pip install --no-cache-dir "$(grep '^pyarrow==' /tmp/requirements.txt)" \
    && cd /tmp \
    && python -c "import urllib.request; urllib.request.urlretrieve('https://www.bytereef.org/software/mpdecimal/releases/mpdecimal-4.0.1.tar.gz','mpdec.tar.gz')" \
    && echo '96d33abb4bb0070c7be0fed4246cd38416188325f820468214471938545b1ac8  mpdec.tar.gz' | sha256sum -c - \
    && tar xzf mpdec.tar.gz && cd mpdecimal-4.0.1 \
    && ./configure --disable-shared && make -j2 && make install \
    && cmake -S /src -B /build -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=OFF \
       -DCFCORE_REQUIRE_PORTFOLIO=ON -DCFCORE_WITH_ARROW=ON -DCFCORE_PYARROW_PYTHON=/usr/local/bin/python \
    && cmake --build /build --target cfcore_cli -j 2

FROM scratch AS app-files
WORKDIR /app/factor-analysis
COPY --from=curves-ui /app/curves-ui/dist-spectrum /app/curve-ui
COPY calculator/cf-normalizer/src /app/calculator/cf-normalizer/src
COPY calculator/examples/independent-subsidy.csv /app/calculator/examples/independent-subsidy.csv
COPY calculator/data/input/key_rate.csv /app/calculator/data/input/key_rate.csv
COPY curves-module/backend/examples/moex-excel-grid-spec.json /app/curves-module/backend/examples/
COPY factor-analysis/service ./service
COPY factor-analysis/src ./src
COPY factor-analysis/examples ./examples
COPY factor-analysis/generate.mjs .

FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SPECTRUM_CFCORE=/usr/local/bin/cfcore \
    SPECTRUM_DATA_DIR=/data/runs SPECTRUM_CURVES_DIR=/data/curves \
    SPECTRUM_CURVE_ASSETS=/app/curve-ui
COPY --from=node /usr/local/bin/node /usr/local/bin/node
WORKDIR /app/factor-analysis
RUN apt-get update && apt-get install -y --no-install-recommends libstdc++6 libatomic1 \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -o 10001 -g 10001 /data /data/runs /data/curves
RUN --mount=type=bind,from=app-files,source=/app,target=/dist \
    --mount=type=bind,from=build,source=/build/core/cfcore,target=/tmp/cfcore \
    --mount=type=bind,source=factor-analysis/requirements.txt,target=/tmp/requirements.txt \
    --mount=type=bind,source=factor-analysis/constraints-linux-amd64.txt,target=/tmp/constraints.txt \
    cp -a /dist/. /app/ && install /tmp/cfcore /usr/local/bin/cfcore \
    && cp /tmp/requirements.txt . \
    && python -m pip install --no-compile --no-cache-dir -r requirements.txt -c /tmp/constraints.txt \
    && python -m pip check && node --version \
    && python -c "from service.fixtures import _midpoints; assert len(_midpoints()) == 23" \
    && python -c "import json,subprocess; flags=json.loads(subprocess.check_output(['cfcore','--features'])); assert all(flags[k] for k in ('portfolio','arrow','parquet','arrow_stream'))"
EXPOSE 8780
CMD ["python", "-m", "service.server", "--bind", "0.0.0.0", "--port", "8780"]
