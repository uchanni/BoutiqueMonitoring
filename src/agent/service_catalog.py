"""Availability targets from the Online Boutique v0.10.7 Kubernetes Services."""

# Service ports are reachable from the probe Pod. For emailservice, the Service
# routes port 5000 to container port 8080.
SERVICES = {
    "frontend": ("http", 80),
    "productcatalogservice": ("tcp", 3550),
    "recommendationservice": ("tcp", 8080),
    "adservice": ("tcp", 9555),
    "cartservice": ("tcp", 7070),
    "currencyservice": ("tcp", 7000),
    "checkoutservice": ("tcp", 5050),
    "paymentservice": ("tcp", 50051),
    "shippingservice": ("tcp", 50051),
    "emailservice": ("tcp", 5000),
}
