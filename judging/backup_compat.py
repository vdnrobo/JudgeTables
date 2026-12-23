"""Read-only upgrade boundary for ZIP backups created before schema version 2."""


def upgrade_v1(data):
    retired = (
        'description','legacy_mode','field_pdf','condition_snapshot','field_snapshot',
        'condition_visible','field_visible','condition_published_at','field_published_at',
    )
    for comp in data['competitions']:
        values = {key:comp.pop(key) for key in retired if key in comp}
        assets = {values.get('field_pdf'),values.get('condition_snapshot',{}).get('pdf'),values.get('field_snapshot',{}).get('pdf')}
        comp['historical_data'] = {'fields':values,'files':sorted(assets-{None,''})}
        for entry in comp['participants']:
            entry['historical_data'] = {key:entry.pop(key) for key in ('organization','contact','status') if key in entry}
    data['version'] = 2
    return data
