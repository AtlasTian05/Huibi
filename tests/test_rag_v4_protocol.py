"""Offline integrity checks for the frozen v4 evaluation, NOT model-quality tests."""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime
from unittest.mock import Mock

import pytest

from scripts import eval_rag_v4 as protocol
from scripts.build_rag_v4 import records
from scripts.eval_rag_v3_regression import check_archive
from src.rag.corpus import load_chunks


def test_fresh_datasets_reproduce_and_separate_old_vs_new_evidence():
    rows, _ = protocol.check()
    generated = records()
    assert list(generated[0] + generated[1]) == rows
    assert len(generated[0]) == 32 and len(generated[1]) == 48
    assert len({r['group'] for r in generated[1]}) == 8
    assert len({r['cluster'] for r in generated[1]}) == 4
    assert len(protocol.check_policy()['exposed_chunk_ids']) == 82
    assert len(load_chunks()) == 91


def test_archive_allows_additions_but_preserves_original_files_and_chunks():
    archived, _ = check_archive()
    assert len(archived) == 148
    assert len(load_chunks()) > 82  # This must NOT invalidate the old sealed corpus.


def test_fresh_validation_rejects_exposed_questions_and_relabelled_evidence():
    rows, _ = protocol.check()
    policy, chunks = protocol.check_policy(), load_chunks()
    changed = copy.deepcopy(rows)
    changed[0]['question'] = protocol.read_rows([protocol.DEV])[0]['question']
    with pytest.raises(ValueError, match='exposed question'):
        protocol.validate(changed, chunks, policy)
    changed = copy.deepcopy(rows)
    changed[0].update(holdout_type='new_evidence', evidence_previously_exposed=False,
                      novelty_note='not actually new', provenance=[{'url':'https://www.ets.org/'}])
    with pytest.raises(ValueError, match='cannot become independent'):
        protocol.validate(changed, chunks, policy)


def test_cluster_assignment_cannot_split_one_shared_fact_group():
    rows, _ = protocol.check()
    rows[0]['cluster'] = 'artificial-independent-observation'
    with pytest.raises(ValueError, match='knowledge clusters'):
        protocol.validate(rows, load_chunks(), protocol.check_policy())


def test_novel_facts_require_official_provenance_and_exposure_note():
    rows, _ = protocol.check()
    novel = next(r for r in rows if r['holdout_type'] == 'new_evidence')
    novel['provenance'][0]['url'] = 'https://example.com/unverified'
    with pytest.raises(ValueError, match='official ETS source'):
        protocol.validate(rows, load_chunks(), protocol.check_policy())


def test_gold_cannot_require_more_chunks_than_the_fixed_cutoff():
    rows, _ = protocol.check()
    chunks = load_chunks()
    rows[0]['evidence'] = [{'source': c.source, 'section_exact': c.section, 'quote': c.text} for c in chunks[:7]]
    with pytest.raises(ValueError, match='k=6'):
        protocol.validate(rows, chunks, protocol.check_policy())


def test_freeze_seal_measurement_chronology_and_durable_receipt():
    policy = json.loads(protocol.POLICY.read_text())
    seal = json.loads(protocol.SEAL.read_text())
    receipt = json.loads(protocol.RECEIPT.read_text())
    assert datetime.fromisoformat(policy['frozen_at']) < datetime.fromisoformat(seal['sealed_at']) < datetime.fromisoformat(receipt['measured_at'])
    assert receipt['seal_sha256'] == hashlib.sha256(protocol.SEAL.read_bytes()).hexdigest()
    assert receipt['summary']['new_evidence']['knowledge_groups'] == 4
    assert receipt['summary']['new_evidence']['count'] == 48
    assert receipt['summary']['new_query_old_evidence']['count'] == 32
    if protocol.FIRST.exists():  # reports/ is ignored; CI validates the durable receipt without it.
        assert receipt['report_sha256'] == hashlib.sha256(protocol.FIRST.read_bytes()).hexdigest()


def test_deleted_local_report_does_not_allow_a_new_first_test(monkeypatch, tmp_path, capsys):
    import sys

    model = Mock(side_effect=AssertionError('gate must reject before optional model loading'))
    monkeypatch.setattr(protocol, 'get_retriever', model)
    monkeypatch.setattr(protocol, 'FIRST', tmp_path / 'deleted-report.json')
    monkeypatch.setattr(protocol, 'check', lambda: ([], {'dependencies': {}}))
    monkeypatch.setattr(protocol, 'dependencies', lambda: {})
    monkeypatch.setattr(sys, 'argv', ['eval_rag_v4', '--run', '--allow-test'])
    with pytest.raises(SystemExit) as exc:
        protocol.main()
    assert exc.value.code == 2
    assert 'already recorded' in capsys.readouterr().err
    model.assert_not_called()


def test_changed_policy_rejected_before_models(monkeypatch):
    import sys

    model = Mock(side_effect=AssertionError('models must stay unloaded'))
    monkeypatch.setattr(protocol, 'get_retriever', model)
    monkeypatch.setattr(protocol, 'code_fingerprint', lambda: {'changed': 'policy'})
    monkeypatch.setattr(sys, 'argv', ['eval_rag_v4', '--run', '--allow-test'])
    with pytest.raises(SystemExit):
        protocol.main()
    model.assert_not_called()
