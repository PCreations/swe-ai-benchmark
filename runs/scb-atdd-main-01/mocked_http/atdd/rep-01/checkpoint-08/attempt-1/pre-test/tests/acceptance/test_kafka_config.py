"""Kafka producer/consumer configuration resolution (override/fallback rules)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import kafkasvc  # noqa: E402


def test_defaults():
    c = kafkasvc.resolve_kafka_config({})
    assert c["enabled"] is False
    assert c["client_id"] == "hmock"
    for side in ("producer", "consumer"):
        assert c[side]["brokers"] == ["kafka:9092"]
        assert c[side]["sasl_enabled"] is False
        assert c[side]["tls_enabled"] is False


def test_shared_values_apply_to_both_sides():
    c = kafkasvc.resolve_kafka_config({
        "HM_KAFKA_ENABLED": "true", "HM_KAFKA_CLIENT_ID": "me",
        "HM_KAFKA_SEED_BROKERS": "a:1, b:2", "HM_KAFKA_SASL_USERNAME": "u",
        "HM_KAFKA_SASL_PASSWORD": "p", "HM_KAFKA_TLS_ENABLED": "true"})
    assert c["enabled"] and c["client_id"] == "me"
    for side in ("producer", "consumer"):
        assert c[side]["brokers"] == ["a:1", "b:2"]
        assert c[side]["sasl_enabled"] and c[side]["tls_enabled"]


def test_overrides_and_separate_sasl_enablement():
    c = kafkasvc.resolve_kafka_config({
        "HM_KAFKA_SASL_USERNAME": "u",
        "HM_KAFKA_SASL_PRODUCER_PASSWORD": "pp",
        "HM_KAFKA_PRODUCER_SEED_BROKERS": "p:1",
        "HM_KAFKA_TLS_CONSUMER_ENABLED": "true"})
    assert c["producer"]["brokers"] == ["p:1"]
    assert c["consumer"]["brokers"] == ["kafka:9092"]
    assert c["producer"]["sasl_enabled"] is True      # u + pp
    assert c["consumer"]["sasl_enabled"] is False     # u + empty password
    assert c["consumer"]["tls_enabled"] is True
    assert c["producer"]["tls_enabled"] is False
