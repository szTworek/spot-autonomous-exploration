FROM node:20-alpine

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm install

COPY . .

EXPOSE 8081

ENV REACT_NATIVE_PACKAGER_HOSTNAME=192.168.137.1
ENV EXPO_OFFLINE=1

CMD ["npx", "expo", "start", "-c", "--lan"]