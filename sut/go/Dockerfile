FROM golang:1.23.4-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download && go mod verify
COPY main.go ./
RUN CGO_ENABLED=0 go build -trimpath -o /out/server .

FROM alpine:3.20
COPY --from=build /out/server /server
ENV PORT=8000
EXPOSE 8000
CMD ["/server"]
