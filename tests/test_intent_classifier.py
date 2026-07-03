from __future__ import annotations

from air_engine.common.intents import IntentRoute
from air_engine.cloud.asr.gemini import _is_implausibly_dense
from air_engine.edge.nlu.intent_classifier import FastIntentClassifier


def test_plain_light_command_stays_local():
    intent = FastIntentClassifier().classify("打开客厅灯")
    assert intent.route == IntentRoute.LOCAL
    assert intent.slots["service"] == "turn_on"


def test_negated_command_is_demoted_to_cloud():
    # Keyword matching would see 打开+灯 and switch the light ON.
    intent = FastIntentClassifier().classify("不要打开客厅灯")
    assert intent.route == IntentRoute.CLOUD
    assert intent.name == "cloud.fallback"


def test_bie_negation_is_demoted_to_cloud():
    intent = FastIntentClassifier().classify("别开灯")
    assert intent.route == IntentRoute.CLOUD


def test_compound_command_is_demoted_to_cloud():
    # Keyword matching would only execute the light and drop the aircon.
    intent = FastIntentClassifier().classify("打开客厅的灯和空调")
    assert intent.route == IntentRoute.CLOUD
    assert intent.name == "cloud.fallback"


def test_sequential_compound_is_demoted_to_cloud():
    intent = FastIntentClassifier().classify("先开灯然后把空调打开")
    assert intent.route == IntentRoute.CLOUD


# --- cloud ASR hallucination guard ---

def test_dense_transcript_is_flagged():
    assert _is_implausibly_dense("啊" * 40, duration_seconds=2.0) is True


def test_normal_transcript_is_not_flagged():
    assert _is_implausibly_dense("打开客厅灯", duration_seconds=1.5) is False


def test_empty_transcript_is_not_flagged():
    assert _is_implausibly_dense("", duration_seconds=2.0) is False
