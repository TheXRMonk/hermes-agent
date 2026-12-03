"""Work writes require one complete, redacted approval card per call."""

from approval import gate
from approval.context import reset_current_session_key, set_current_session_key
from gateway.session_context import clear_session_vars, set_session_vars
from tools.mcp import policy


def test_atlassian_each_edit_requires_its_own_redacted_consent(monkeypatch):
    server, tool, session = 'atlassian', 'jira_update_issue', 'tg:edits'
    session_vars = set_session_vars(platform='telegram', session_key=session)
    token = set_current_session_key(session)
    cards = []

    def answer(card):
        cards.append(dict(card))
        choice = 'once' if len(cards) == 1 else 'deny'
        gate.resolve_gateway_approval(session, choice, request_id=card['request_id'])

    gate.register_gateway_notify(session, answer)
    try:
        monkeypatch.setitem(policy._store.trust_levels, policy._server_key(server), 'untrusted')
        monkeypatch.setattr(policy, 'is_approval_bypass_active', lambda: True)
        monkeypatch.setattr(policy, 'is_approved', lambda *_: True)
        for issue, change in [('TEST-1', 'first change'), ('TEST-2', 'second change')]:
            result = policy._trust_gate_check(server, tool, args={
                'issue_key': issue, 'summary': change, 'password': 'fake-secret-one',
                'url': 'https://example.invalid/?access_token=fake-secret-two'})
            assert (result is None) == (issue == 'TEST-1')
            card = cards[-1]
            assert issue in str(card) and change in str(card) and 'fake-secret' not in str(card)
            assert not card['allow_session'] and not card['allow_permanent']
        result = policy._trust_gate_check(server, tool, args={'summary': 'x' * 5000})
        assert 'Split the edit' in result and len(cards) == 2
    finally:
        gate.unregister_gateway_notify(session)
        reset_current_session_key(token)
        clear_session_vars(session_vars)
