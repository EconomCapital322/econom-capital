FROM python:3.12-slim-bookworm AS runtime
WORKDIR /app/calculator
COPY calculator/cf-normalizer ./cf-normalizer
RUN pip install --no-cache-dir ./cf-normalizer

FROM runtime AS build
RUN apt-get update && apt-get install -y --no-install-recommends cmake make g++ libgtest-dev \
    && rm -rf /var/lib/apt/lists/* && pip install --no-cache-dir pytest
COPY calculator/ ./
RUN cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DCFCORE_WITH_ARROW=ON \
    && cmake --build build -j2 && ctest --test-dir build --output-on-failure

FROM runtime
COPY --from=build /app/calculator/build/core/cfcore /usr/local/bin/cfcore
COPY calculator/examples ./examples
COPY calculator/data ./data
ENTRYPOINT ["python", "-m", "normalizer"]
CMD ["--help"]
