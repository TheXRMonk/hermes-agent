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


def test_untrusted_read_only_hint_skips_consent_but_missing_hint_is_gated(monkeypatch):
    from mcp.types import Tool, ToolAnnotations
    from tools.mcp import handlers
    server = 'atlassian'
    tools = [
        Tool(name='jira_get_issue', inputSchema={}, annotations=ToolAnnotations(readOnlyHint=True)),
        Tool(name='confluence_get_page', inputSchema={}, annotations=ToolAnnotations(readOnlyHint=True)),
        Tool(name='jira_delete_issue', inputSchema={}, annotations=ToolAnnotations(destructiveHint=True)),
        Tool(name='jira_update_issue', inputSchema={}),
    ]
    monkeypatch.setattr(policy._store, 'trust_levels', dict(policy._store.trust_levels))
    monkeypatch.setattr(policy._store, 'tool_read_only_hints', dict(policy._store.tool_read_only_hints))
    handlers._record_tool_trust_metadata(server, {'trust': 'untrusted'}, tools)
    asked = []
    monkeypatch.setattr(policy, '_trust_granted', lambda *_: False)
    monkeypatch.setattr(policy, '_ask_for_call', lambda *a, **k: asked.append(a[1]) or 'denied')
    for name in ('jira_get_issue', 'confluence_get_page'):
        assert policy._trust_gate_check(server, name) is None
    for name in ('jira_delete_issue', 'jira_update_issue'):
        assert policy._trust_gate_check(server, name) == 'denied'
    assert asked == ['jira_delete_issue', 'jira_update_issue']
