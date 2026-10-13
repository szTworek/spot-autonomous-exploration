# Używamy obrazu Node.js (najlepiej odpowiadającego LTS)
FROM node:20-alpine

WORKDIR /app

# Kopiujemy pliki pakietów i instalujemy zależności
COPY package.json package-lock.json ./
RUN npm install

# Kopiujemy kod projektu
COPY . .

# Wystawiamy port dla Expo i Metro Bundlera
EXPOSE 8081

# Wymuszamy adres IP hotspotu z poziomu zmiennej (można ją nadpisać w docker-compose)
ENV REACT_NATIVE_PACKAGER_HOSTNAME=192.168.137.1
ENV EXPO_OFFLINE=1

# Uruchamiamy Expo
CMD ["npx", "expo", "start", "-c", "--lan"]