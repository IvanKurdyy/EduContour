FROM node:22-alpine AS ui
WORKDIR /ui
RUN npm pack vue@3.5.18 && tar xzf vue-3.5.18.tgz
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY src/ .
COPY --from=ui /ui/package/dist/vue.global.prod.js static/vue.js
USER 65534:65534
CMD ["uvicorn","main:app","--host","0.0.0.0","--port","8082"]
