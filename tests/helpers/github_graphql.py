"""The answers of `gh api graphql` to the reads of ``devloop.github.GitHub`` that were porcelain
commands of `gh` (#1159: `gh issue list/view`, `gh pr list/view`), built from issues and PRs in
the form the porcelain ``--json`` gave them, which the client gives its callers again."""

import json


def graphql_node(raw):
    """``raw``, an issue or a PR in the form of the porcelain ``--json``, as GraphQL gives it:
    its author with ``__typename`` (an ``app/<slug>`` with ``is_bot`` is a ``Bot`` whose login
    is ``<slug>``), its labels as a connection."""
    node = dict(raw)
    author = node.get('author')
    if isinstance(author, dict):
        login = author.get('login') or ''
        if author.get('is_bot') and login.startswith('app/'):
            node['author'] = {'__typename': 'Bot', 'login': login[len('app/'):]}
        else:
            node['author'] = {'__typename': 'User', 'login': login, 'id': author.get('id'),
                              'name': author.get('name')}
    if 'labels' in node:
        node['labels'] = {'nodes': list(node['labels'] or ())}
    return node


def connection(nodes):
    """A connection of GraphQL with ``nodes`` (porcelain form) and no other page."""
    return {'pageInfo': {'hasNextPage': False, 'endCursor': None},
            'nodes': [graphql_node(n) for n in nodes]}


def query_of(argv):
    """The GraphQL query of the `gh api graphql` with ``argv``."""
    return next(a[len('query='):] for a in argv if a.startswith('query='))


def graphql_answer(argv, issues=(), prs=(), view=None):
    """The ``data`` of the answer to the `gh api graphql` with ``argv``: ``issues`` for the
    list of the issues, ``prs`` for the lists of the PRs and the search, ``view`` (porcelain
    form, None: not found) for a single issue or PR."""
    query = query_of(argv)
    if 'issueOrPullRequest(' in query:
        node = graphql_node(view) if view is not None else None
        if node is not None:
            # Its state under the alias of its kind (``github._ISSUE_STATES``): a PR's when
            # merged, an issue's otherwise.
            if 'state' in node:
                alias = 'prState' if node['state'] == 'MERGED' else 'issueState'
                node[alias] = node.pop('state')
            # A comment's author is a bare login there as here.
            node['comments'] = {'pageInfo': {'hasNextPage': False, 'endCursor': None},
                                'nodes': list(view.get('comments') or ())}
        return {'repository': {'issueOrPullRequest': node}}
    if 'pullRequest(' in query:
        return {'repository': {'pullRequest': graphql_node(view) if view is not None else None}}
    if 'search(' in query:
        return {'search': connection(prs)}
    if 'issues(' in query:
        return {'repository': {'issues': connection(issues)}}
    if 'pullRequests(' in query:
        return {'repository': {'pullRequests': connection(prs)}}
    raise AssertionError(f'unexpected GraphQL query: {query}')


def graphql_out(argv, **kwargs):
    """The stdout of the `gh api graphql` with ``argv``, as ``graphql_answer``."""
    return json.dumps({'data': graphql_answer(argv, **kwargs)})
