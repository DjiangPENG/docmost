FROM node:24-bookworm-slim
WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm install --omit=dev --registry=https://mirrors.cloud.tencent.com/npm/ --no-audit --no-fund
COPY src /app/src
RUN mkdir -p /data
ENV PORT=3052 NODE_ENV=production
EXPOSE 3052
CMD ["node", "src/server.mjs"]
