"""Unit tests for Fellegi-Sunter scoring + the three-tier decision (no DB)."""

from __future__ import annotations

from app.resolution.decide import classify
from app.resolution.scoring import Candidate, score_pair


def _c(name, domain=None, org=None, local=None):
    return Candidate(person_id=name, name=name, domain=domain, org_id=org, email_local=local)


def test_exact_name_plus_same_domain_is_auto():
    a = _c("Jane Doe", domain="acme.com", org="o1", local="jane")
    b = _c("Jane Doe", domain="acme.com", org="o1", local="jane.doe")
    prob, _ = score_pair(a, b, name_u_exact=0.001)
    assert classify(prob) == "auto"


def test_name_only_never_auto_merges():
    # Even an exact, rare name with no corroborating signal must require confirmation.
    prob, _ = score_pair(_c("Jane Doe"), _c("Jane Doe"), name_u_exact=0.001)
    assert classify(prob) == "confirm"


def test_dissimilar_name_is_new():
    prob, _ = score_pair(_c("Bob Smith"), _c("Alice Nguyen"))
    assert classify(prob) == "new"


def test_term_frequency_downweights_common_names():
    a = _c("John Smith", domain="acme.com")
    b = _c("John Smith", domain="acme.com")
    rare = score_pair(a, b, name_u_exact=0.001)[0]
    common = score_pair(a, b, name_u_exact=0.2)[0]
    assert rare > common  # a common shared name is weaker evidence


def test_different_domain_argues_against():
    same = score_pair(_c("Ann Lee", domain="acme.com"), _c("Ann Lee", domain="acme.com"), name_u_exact=0.05)[0]
    diff = score_pair(_c("Ann Lee", domain="acme.com"), _c("Ann Lee", domain="beta.io"), name_u_exact=0.05)[0]
    assert same > diff


def test_classify_bands():
    assert classify(0.99) == "auto"
    assert classify(0.7) == "confirm"
    assert classify(0.2) == "new"
