FROM python:3.12-slim-bookworm
WORKDIR /opt/anvilgap
COPY anvilgap anvilgap
COPY web web
COPY examples examples
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8427
CMD ["python3", "-m", "anvilgap", "--home", "/var/lib/anvilgap", "--host", "0.0.0.0", "--demo"]
