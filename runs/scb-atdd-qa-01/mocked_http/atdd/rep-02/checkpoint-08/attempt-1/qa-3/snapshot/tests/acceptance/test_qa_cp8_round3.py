"""QA round 3 for checkpoint 8: earlier-checkpoint regressions with gRPC on.

The scenarios QA reports as failing (helpers -> 500, HTTP log fields,
send_http without body, restart after delete-all, AMQP consumers, Kafka
config overrides / payload_from_file) already pass in their original
modules, where every server runs with gRPC disabled. What changed in this
checkpoint is the gRPC server, and QA runs its whole suite against the
checkpoint-8 configuration. Every scenario below is the earlier acceptance
test re-run unchanged, except that the server process also gets
`HM_GRPC_ENABLED=true` on a free port, with no gRPC behaviors and no
descriptor-set config (the spec says startup must still succeed then, and
the other channels must keep working).
"""
import os
import socket

import pytest

import test_cp3_redis_and_send_http as cp3
import test_cp5_admin_api as cp5
import test_qa_cp2_round1 as qa2r1
import test_qa_cp4_round2 as qa4r2
import test_qa_cp5_round1 as qa5r1
import test_qa_cp7_round2 as qa7r2
import test_qa_cp7_round3 as qa7r3
import test_qa_cp8_round2 as qa8r2
import test_qa_round1 as qa1r1


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(autouse=True)
def grpc_enabled(monkeypatch):
    # start_server and the tmp_path-based launchers copy os.environ.
    monkeypatch.setenv("HM_GRPC_ENABLED", "true")
    monkeypatch.setenv("HM_GRPC_HOST", "127.0.0.1")
    monkeypatch.setenv("HM_GRPC_PORT", str(_free_port()))
    monkeypatch.delenv("HM_GRPC_DESCRIPTOR_SET_PATHS", raising=False)


# fixtures used by the re-run scenarios
receiver = cp3.receiver
broker = qa7r3.broker

# checkpoint 1: http log required fields
test_grpc_on_http_log_required_fields = \
    qa1r1.test_http_log_has_required_fields_with_request_and_response_bodies
test_grpc_on_http_log_required_fields_brokers = \
    qa7r2.test_http_log_required_fields_with_brokers_enabled

# checkpoint 2: helper functions
test_grpc_on_additional_helpers = qa2r1.test_additional_helpers_with_sprig_functions
test_grpc_on_helpers_gjson_regex_hmac = \
    qa2r1.test_helpers_gjson_regex_and_hmac_with_sprig_functions
test_grpc_on_regex_submatch_index_ordering = qa8r2.test_regex_find_all_submatch_index_ordering
test_grpc_on_regex_submatch_index_no_match = qa8r2.test_regex_find_all_submatch_index_no_match
test_grpc_on_hmac_variants = qa8r2.test_hmac_helper_variants_with_gjson

# checkpoint 3: send_http without body
test_grpc_on_send_http_no_body = qa4r2.test_send_http_no_body_ordered_before_reply

# checkpoint 5: restart keeps fs + sets after delete-all
test_grpc_on_delete_all_keeps_fs_and_sets = cp5.test_delete_all_templates_keeps_fs_and_sets
test_grpc_on_restart_preserves_fs_and_sets = \
    qa5r1.test_restart_same_templates_dir_preserves_fs_and_sets_after_delete_all

# checkpoint 7: AMQP consumers (in-process fake AMQP broker)
test_grpc_on_amqp_publish_on_message = qa7r3.test_amqp_publish_on_message
test_grpc_on_amqp_default_queue = qa7r3.test_amqp_default_queue_is_routing_key
test_grpc_on_amqp_condition_filter = qa7r3.test_amqp_condition_filter
test_grpc_on_amqp_multi_behavior_order = qa7r3.test_amqp_multi_behavior_order
test_grpc_on_amqp_payload_from_file_default_queue_condition = \
    qa7r3.test_amqp_payload_from_file_and_default_queue_condition
test_grpc_on_amqp_reconnect_after_drop = qa7r3.test_amqp_reconnect_after_drop

# checkpoint 7: Kafka config overrides and payload_from_file escaping
test_grpc_on_kafka_consumer_username_override = \
    qa7r2.test_kafka_consumer_username_override_reported_without_password
test_grpc_on_kafka_overrides_per_role = qa7r2.test_kafka_overrides_resolved_per_role
test_grpc_on_kafka_payload_from_file_escaping = \
    qa7r2.test_publish_payload_from_file_keeps_json_escaping_in_template
