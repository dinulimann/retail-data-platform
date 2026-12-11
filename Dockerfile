FROM python:3.13-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
# editable, so the package finds sources/, warehouse/ and transform/ next to it
RUN pip install --no-cache-dir -e ".[transform]"
COPY sources ./sources
COPY warehouse ./warehouse
COPY transform ./transform

ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["rdp"]
