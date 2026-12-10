FROM python:3.12.8-slim
WORKDIR /app
# Зависимости ставятся строго по хэшам из lock-файла (экспорт uv.lock).
# Индекс PyPI можно заменить зеркалом: PIP_INDEX_URL=... make up
ARG PIP_INDEX_URL=https://pypi.org/simple
COPY requirements.lock.txt ./
RUN pip install --no-cache-dir --index-url ${PIP_INDEX_URL} --require-hashes -r requirements.lock.txt
COPY generator.py ./
ENTRYPOINT []
CMD ["python", "generator.py", "--help"]
