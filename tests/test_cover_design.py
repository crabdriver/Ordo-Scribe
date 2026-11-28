import copy
import json

import pytest

from ordo_scribe import cover_design as cover


DESIGN = {'type': 'scene', 'palette': 'warm', 'rendering': 'hand-drawn', 'mood': 'balanced',
          'subject': '雨中修补小船的人', 'composition': '居中，左右留出河岸',
          'lighting': '暖光照亮主体', 'rationale': '变化中调整方法'}
ARTICLE = {'title': '变化之后', 'body': '先看变化，再调整原先的计划。'}


class Client:
    def __init__(self, design=DESIGN):
        self.design = design
        self.calls = []

    def complete_text(self, **kwargs):
        self.calls.append(kwargs)
        return json.dumps(self.design, ensure_ascii=False)


def prepare(tmp_path, client=None, **kwargs):
    return cover.prepare_prompt(tmp_path, ARTICLE, '看清变化', 'wendao-2:test',
                                cover.load_contract(), lambda: client or Client(), **kwargs)


def test_saved_plan_reused_after_image_failure_and_missing_prompt_recovered(tmp_path):
    client = Client()
    prompt = prepare(tmp_path, client)
    saved = tmp_path / 'prompts/01-cover.md'
    assert saved.read_text() == prompt
    assert len(client.calls) == 1
    assert json.loads(client.calls[0]['user_prompt'])['article'] == ARTICLE
    saved.unlink()  # crash after plan saved, before final prompt write
    assert prepare(tmp_path, client) == prompt
    assert len(client.calls) == 1 and saved.read_text() == prompt


@pytest.mark.parametrize('change', [
    lambda d: d.update(type='typography'), lambda d: d.update(palette='unknown'),
    lambda d: d.update(mood='bold'), lambda d: d.update(subject=''),
    lambda d: d.update(composition=42), lambda d: d.update(lighting='x' * 1501),
    lambda d: d.update(extra='unrequested'),
])
def test_invalid_model_design_never_saves_or_falls_back(tmp_path, change):
    design = dict(DESIGN); change(design)
    with pytest.raises(ValueError):
        prepare(tmp_path, Client(design))
    assert not list(tmp_path.rglob('*'))


@pytest.mark.parametrize('target', ['article', 'design', 'prompt', 'missing-plan', 'missing-prompt'])
def test_changed_or_incomplete_saved_plan_stops_without_model(tmp_path, target):
    client = Client()
    prepare(tmp_path, client)
    plan = tmp_path / 'cover-plan.json'
    prompt = tmp_path / 'prompts/01-cover.md'
    data = json.loads(plan.read_text())
    if target == 'article':
        data['input_hash'] = 'different'
        plan.write_text(json.dumps(data))
    elif target == 'design':
        data['design']['subject'] = '不相关的另一个画面'
        plan.write_text(json.dumps(data))
    elif target == 'prompt':
        prompt.write_text('changed')
    elif target == 'missing-plan':
        plan.unlink()
    else:
        prompt.unlink()
    with pytest.raises(ValueError):
        prepare(tmp_path, client, existing_only=True)
    assert len(client.calls) == 1


def test_unknown_existing_image_not_adopted(tmp_path):
    (tmp_path / 'cover.png').write_bytes(b'old image')
    with pytest.raises(ValueError, match='缺少封面策划'):
        prepare(tmp_path)


@pytest.mark.parametrize('field,value', [('schema_version', True), ('text', 'title-only'),
    ('mood', 'bold'), ('types', []), ('palettes', ['warm', 'warm']), ('renderings', ['../escape'])])
def test_invalid_config_fails_before_model(tmp_path, monkeypatch, field, value):
    settings = copy.deepcopy(cover.load_contract()['settings'])
    settings[field] = value
    (tmp_path / 'cover-settings.json').write_text(json.dumps(settings))
    monkeypatch.setattr(cover, 'PROMPTS', tmp_path)
    with pytest.raises(ValueError):
        cover.load_contract()


def test_style_and_technical_contract_changes_change_generation_hash(tmp_path, monkeypatch):
    from ordo_scribe import writer
    before = writer.generation_hash({'test': True})
    for p in cover.PROMPTS.iterdir():
        if p.is_file():
            (tmp_path / p.name).write_bytes(p.read_bytes())
    settings = cover.load_contract()['settings']
    settings['palettes'] = ['warm']
    (tmp_path / 'cover-settings.json').write_text(json.dumps(settings))
    monkeypatch.setattr(cover, 'PROMPTS', tmp_path)
    assert writer.generation_hash({'test': True}) != before
    assert cover.load_contract()['upstream']['commit'] == '1567581c26ec29f4216c6e6835415bf30343b0e3'
