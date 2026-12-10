"""The label ``tracking:attiva`` of the tracking issues in use (#690), read once for the text of
``devloop status`` and for its JSON (#1005): the issues the configuration names, and those
that have the label. Read only: the labels are the operator's."""

TRACKING_ACTIVE = 'tracking:attiva'
# The keys of the configuration that name a tracking issue, in the order of the text.
KEYS = ('[report] issue', '[run].alert_issue', '[direction] issue')


def tracking_issues(cfg):
    """The tracking issues the configuration names (#690), ``{number: [keys]}`` in the order of
    the keys: an issue named by more keys (the diary that is also the issue of the alerts) once."""
    found = {}
    for key, number in zip(KEYS, (cfg.report.issue, cfg.run.alert_issue, cfg.direction.issue)):
        if number:
            found.setdefault(number, []).append(key)
    return found


def read(gh):
    """``(exists, labelled)``: whether the repository has the label, and the numbers of the
    issues and PRs with it, open or closed (an empty set without the label, which is not
    listed then). Raises what ``gh`` raises."""
    if TRACKING_ACTIVE not in set(gh.repo_labels()):
        return False, set()
    return True, set(gh.labelled_numbers(TRACKING_ACTIVE))
