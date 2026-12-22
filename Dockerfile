FROM python:3.12-slim-trixie AS sqlite
RUN apt-get update && apt-get install -y --no-install-recommends build-essential ca-certificates
WORKDIR /build
RUN python -c "import urllib.request,hashlib; data=urllib.request.urlopen('https://www.sqlite.org/2026/sqlite-autoconf-3550000.tar.gz',timeout=60).read(); assert hashlib.sha3_256(data).hexdigest()=='21ba795069fe2197759d1622c281c299e1953c6640c327bc5604e2b0a8367a27'; open('sqlite.tar.gz','wb').write(data)" \
 && tar -xzf sqlite.tar.gz --strip-components=1 \
 && ./configure --prefix=/opt/sqlite --disable-static --enable-fts5 \
 && make -j2 && make install

FROM python:3.12-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 EXAMNOTEBOOK_CLOUD=1 EXAM_CLOUD_ROOT=/state \
    EXAMNOTEBOOK_SOFFICE=/opt/office-offline HOME=/tmp/home HF_HUB_OFFLINE=1 \
    OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-writer libreoffice-impress libreoffice-calc fonts-noto-cjk python3-seccomp libgomp1 \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd -g 10001 exam && useradd -M -u 10001 -g exam exam
COPY --from=sqlite /opt/sqlite/lib/ /usr/local/lib/
RUN ldconfig && python -c "import sqlite3;print(sqlite3.sqlite_version);assert sqlite3.sqlite_version_info>=(3,51,3)"
WORKDIR /app
COPY backend/requirements.txt /app/
RUN grep -v '^openai-codex' requirements.txt > cloud.txt && pip install --no-cache-dir -r cloud.txt
COPY frontend/dist /app/frontend/dist
COPY backend /app/backend
COPY --chmod=0555 deploy/office-offline /opt/office-offline
USER 10001:10001
RUN /opt/office-offline --version && python -c "from backend.cloud.config import check_runtime; check_runtime()"
HEALTHCHECK --interval=30s --timeout=6s --start-period=45s --retries=3 CMD ["python","-m","backend.cloud.health"]
CMD ["python","-m","backend.cloud","gateway","--container"]
