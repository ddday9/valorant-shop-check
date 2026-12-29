FROM python:3.13-slim
WORKDIR /srv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY scripts scripts
RUN useradd --system --uid 10001 vitrina && mkdir data && chown vitrina data
USER vitrina
VOLUME /srv/data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"
# Один процесс: бот, рассылка и блокировки refresh-токенов рассчитаны на это
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
