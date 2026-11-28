"""Baoyu visual references adapted to the unattended Harness Python entry."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from shared.state import save_state, write_text_atomic

ROOT = Path(__file__).resolve().parents[1]
PROMPTS = ROOT / 'prompts/wendao'
VENDOR = ROOT / 'vendor/baoyu-cover-image'
CHOICES = {
    'types': {'metaphor', 'scene'},
    'palettes': {'warm', 'elegant', 'retro'},
    'renderings': {'hand-drawn', 'painterly', 'screen-print'},
}


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def load_contract() -> dict:
    settings = json.loads((PROMPTS / 'cover-settings.json').read_text(encoding='utf-8'))
    if (set(settings) != {'schema_version', *CHOICES, 'mood', 'text'}
            or type(settings['schema_version']) is not int or settings['schema_version'] != 1
            or settings['mood'] != 'balanced' or settings['text'] != 'none'):
        raise ValueError('封面配置必须使用 schema 1、balanced、none')
    for key, allowed in CHOICES.items():
        values = settings[key]
        if (not isinstance(values, list) or not values
                or any(not isinstance(v, str) or v not in allowed for v in values)
                or len(set(values)) != len(values)):
            raise ValueError(f'封面配置 {key} 无效')
    names = ['types.md', 'dimensions/mood.md']
    names += [f'{kind}/{name}.md' for kind in ('palettes', 'renderings') for name in settings[kind]]
    payload = {
        'adapter_version': 1, 'settings': settings,
        'system': (PROMPTS / 'cover-design.md').read_text(encoding='utf-8'),
        'technical': (ROOT / 'prompts/generate_cover.md').read_text(encoding='utf-8'),
        'references': {name: (VENDOR / 'references' / name).read_text(encoding='utf-8') for name in names},
        'upstream': json.loads((VENDOR / 'UPSTREAM.json').read_text(encoding='utf-8')),
    }
    return {**payload, 'hash': digest(payload)}


def validate_design(design, settings: dict) -> None:
    fields = {'type', 'palette', 'rendering', 'mood', 'subject', 'composition', 'lighting', 'rationale'}
    if not isinstance(design, dict) or set(design) != fields:
        raise ValueError('封面策划字段无效')
    for key in fields:
        if not isinstance(design[key], str) or not design[key].strip() or len(design[key]) > 1500:
            raise ValueError(f'封面策划 {key} 必须为非空短文本')
    for key in ('type', 'palette', 'rendering'):
        if design[key] not in settings[key + 's']:
            raise ValueError(f'封面策划 {key} 不在配置范围')
    if design['mood'] != settings['mood']:
        raise ValueError('封面策划 mood 不在配置范围')


def render_prompt(design: dict, contract: dict) -> str:
    references = contract['references']
    return '\n\n'.join([
        '创作一张有辨识度的编辑插画。下列 JSON 是画面方案，禁止将字段或内容渲染为文字。',
        json.dumps(design, ensure_ascii=False, indent=2, sort_keys=True),
        references[f'palettes/{design["palette"]}.md'],
        references[f'renderings/{design["rendering"]}.md'],
        '以下技术要求优先于风格参考中的文字、Logo、边框或排版建议。画面完全无字。'
        '不冒充新闻现场或真实人物照片，不含宗教符号。主体位于中央安全区。',
        contract['technical'],
    ])


def prepare_prompt(asset_dir: Path, article: dict, thesis: str, generation: str,
                   contract: dict, client_factory, *, existing_only: bool = False) -> str:
    """Persist plan before image generation; reject stale or altered checkpoints."""
    plan_path = asset_dir / 'cover-plan.json'
    prompt_path = asset_dir / 'prompts/01-cover.md'
    request = {'article': article, 'thesis': thesis}
    input_hash = digest({**request, 'generation': generation, 'cover_contract': contract['hash']})
    if plan_path.exists():
        saved = json.loads(plan_path.read_text(encoding='utf-8'))
        if not isinstance(saved, dict) or saved.get('schema_version') != 1 or saved.get('input_hash') != input_hash:
            raise ValueError('封面策划检查点与当前全文或配置不匹配，保留现场')
        design = saved.get('design')
    else:
        if existing_only or prompt_path.exists() or (asset_dir / 'cover.png').exists():
            raise ValueError('缺少封面策划来源记录，保留现场')
        raw = client_factory().complete_text(
            system_prompt=contract['system'] + '\n\n' + json.dumps({
                'settings': contract['settings'], 'references': contract['references']}, ensure_ascii=False),
            user_prompt=json.dumps(request, ensure_ascii=False),
        )
        design = json.loads(raw)
        saved = None
    validate_design(design, contract['settings'])
    prompt = render_prompt(design, contract)
    prompt_hash = hashlib.sha256(prompt.encode()).hexdigest()
    if saved is not None and saved.get('prompt_sha256') != prompt_hash:
        raise ValueError('封面策划或提示词摘要不匹配，保留现场')
    if prompt_path.exists() and prompt_path.read_text(encoding='utf-8') != prompt:
        raise ValueError('封面提示词文件被修改，保留现场')
    if existing_only and not prompt_path.exists():
        raise ValueError('已封存包缺少封面提示词，保留现场')
    if saved is None:
        save_state(plan_path, {'schema_version': 1, 'input_hash': input_hash, 'design': design,
                              'prompt_sha256': prompt_hash, 'cover_contract_hash': contract['hash'],
                              'upstream_commit': contract['upstream']['commit']})
    if not prompt_path.exists():
        write_text_atomic(prompt_path, prompt)
    return prompt
