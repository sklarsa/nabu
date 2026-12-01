# smokescreen: SSRF-filtering egress proxy (Stripe). Denies private, loopback and other
# non-public addresses after DNS resolution, including on redirects.
FROM golang:1.26-bookworm AS build
RUN CGO_ENABLED=0 go install github.com/stripe/smokescreen@v1.0.1
FROM gcr.io/distroless/static-debian12:nonroot
COPY --from=build /go/bin/smokescreen /smokescreen
EXPOSE 4750
ENTRYPOINT ["/smokescreen", "--listen-ip=0.0.0.0", "--listen-port=4750"]
