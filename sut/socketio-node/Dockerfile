FROM node:22.12.0-slim
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev
COPY server.js ./
ENV NODE_ENV=production PORT=8000
EXPOSE 8000
CMD ["node", "server.js"]
