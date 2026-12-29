FROM python:3.13-slim

# Para revisar los capítulos: Tesseract lee sus páginas, en español o en inglés, y reconoce si siguen en japonés o coreano.
COPY requirements.txt /tmp/
RUN apt-get update && apt-get install -y --no-install-recommends \
      tesseract-ocr tesseract-ocr-spa tesseract-ocr-eng tesseract-ocr-osd tesseract-ocr-jpn \
 && rm -rf /var/lib/apt/lists/* && pip install --no-cache-dir -r /tmp/requirements.txt

# Solo para novelas ligeras: lightnovel-crawler y Chromium ocupan bastante.
ARG NOVELAS=no
RUN if [ "$NOVELAS" = si ]; then \
      apt-get update && apt-get install -y --no-install-recommends chromium chromium-driver xvfb xauth fonts-liberation ca-certificates \
      && rm -rf /var/lib/apt/lists/* && pip install --no-cache-dir lightnovel-crawler pysocks; \
    fi
ENV CHROME_BIN=/usr/bin/chromium PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

WORKDIR /app
COPY *.py ./
RUN printf '#!/bin/sh\nexec python3 /app/manga-add.py "$@"\n' > /usr/local/bin/manga-add \
 && printf '#!/bin/sh\nexec python3 /app/manga-novela.py "$@"\n' > /usr/local/bin/manga-novela \
 && printf '#!/bin/sh\nexec python3 /app/revisar-capitulos.py "$@"\n' > /usr/local/bin/revisar-capitulos \
 && chmod +x /usr/local/bin/manga-add /usr/local/bin/manga-novela /usr/local/bin/revisar-capitulos \
 && mkdir -p /datos /biblioteca && chown 1000:1000 /datos /biblioteca

USER 1000:1000
EXPOSE 8091
CMD ["python3", "manga-web.py"]
