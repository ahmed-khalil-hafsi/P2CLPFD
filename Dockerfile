# P2CLPFD with its engine. Needs no network, no root and no writable disk to run:
#   docker build -t p2clpfd .
#   docker run --rm --network none --read-only -v "$PWD:/data:ro" p2clpfd quotes.csv
FROM python:3.15-slim-trixie

RUN apt-get update \
 && apt-get install -y --no-install-recommends swi-prolog-nox \
 && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md LICENSE /src/
COPY p2clpfd /src/p2clpfd
RUN pip install --no-cache-dir /src && rm -rf /src

RUN useradd --create-home buyer
USER buyer
WORKDIR /data
ENTRYPOINT ["p2clpfd"]
CMD ["--help"]
