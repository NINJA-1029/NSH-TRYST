FROM python:3.12-slim
WORKDIR /app
ENV OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt .
RUN --mount=type=secret,id=proxy_ca,target=/run/secrets/ca.pem if [ -f /run/secrets/ca.pem ]; then export PIP_CERT=/run/secrets/ca.pem; fi && pip install --no-cache-dir -r requirements.txt
COPY --chown=65534:65534 data/ data/
COPY --chown=65534:65534 web/ web/
COPY --chown=65534:65534 *.py ./
USER 65534
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health')"
CMD ["python","main.py"]
