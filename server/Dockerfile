# syntax=docker/dockerfile:1

# Build stage
FROM golang:1.23-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/server .

# Runtime stage
FROM alpine:3.20
WORKDIR /app
COPY --from=build /out/server ./server
RUN adduser -D -u 10001 app
USER app
EXPOSE 8080
CMD ["./server"]
