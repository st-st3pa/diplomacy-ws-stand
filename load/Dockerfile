FROM python:3.12.8-slim
WORKDIR /app
# Зависимости ставятся строго по хэшам из lock-файла (экспорт uv.lock)
COPY requirements.lock.txt ./
RUN pip install --no-cache-dir --index-url https://pypi.tuna.tsinghua.edu.cn/simple --require-hashes -r requirements.lock.txt
COPY generator.py ./
ENTRYPOINT []
CMD ["python", "generator.py", "--help"]
