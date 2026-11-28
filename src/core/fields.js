// Form model for the public registration form.
//
// FIELDS are the stable, canonical form steps. Their *rendered order* is
// derived (see ordering.js) so that conditional supplemental items can appear
// and be reordered without ever mutating the canonical definition.
//
// Labels double as screen-reader heading text. Accessible names/values/
// descriptions are always derived from the *current seat's own* values (see
// projection.js); a stale label must never be transplanted into another
// person's session.

export const PUBLIC_CATEGORIES = [
  { id: 'subject', label: '事项与身份' },
  { id: 'contact', label: '联系与备注' },
  { id: 'hold', label: '暂存与确认' },
  { id: 'status', label: '提醒与回执' },
];

export const FIELDS = [
  {
    id: 'event',
    label: '公开事项',
    help: '选择本次公开办理的事项类型。',
    public: true,
    category: 'subject',
    kind: 'select',
    required: true,
    options: [
      { value: 'consult', label: '现场咨询' },
      { value: 'material', label: '材料补正' },
      { value: 'review', label: '结果复核' },
    ],
    scanOptions: ['consult', 'material', 'review'],
  },
  {
    id: 'identity',
    label: '办事人身份',
    help: '选择办事人身份，决定后续需要补充的材料。',
    public: true,
    category: 'subject',
    kind: 'select',
    required: true,
    options: [
      { value: 'individual', label: '个人' },
      { value: 'agent', label: '代理人' },
      { value: 'org', label: '单位经办' },
    ],
    scanOptions: ['individual', 'agent', 'org'],
  },
  {
    // Supplemental item: appears only after 身份=代理人 turns it meaningful,
    // and is reordered to sit immediately after `identity`.
    id: 'authorization',
    label: '代理授权补充项',
    help: '仅当身份为代理人时出现：填写授权文书编号。',
    public: true,
    category: 'subject',
    kind: 'text',
    required: true,
    after: 'identity',
    relevant: (values) => values.identity === 'agent',
    scanOptions: ['AG-001', 'AG-002', 'AG-003'],
  },
  {
    // Supplemental item: appears only for 事项=材料补正.
    id: 'materialDetail',
    label: '补正材料说明',
    help: '仅当事项为材料补正时出现：说明需要补正的材料。',
    public: true,
    category: 'subject',
    kind: 'text',
    required: true,
    after: 'event',
    relevant: (values) => values.event === 'material',
    scanOptions: ['补充户口本复印件', '补充授权书', '补充缴费凭证'],
  },
  {
    id: 'contact',
    label: '联系方式',
    help: '填写可接收回执的电话或邮箱。',
    public: true,
    category: 'contact',
    kind: 'text',
    required: true,
    inputMode: 'tel',
    scanOptions: ['13800000001', '13800000002', 'admit@example.org'],
  },
  {
    id: 'note',
    label: '公开备注',
    help: '可选的公开备注，会同时显示在导办示范投影上。',
    public: true,
    category: 'contact',
    kind: 'text',
    required: false,
    scanOptions: ['无', '需轮椅通道', '需手语协助'],
  },
  {
    id: 'hold',
    label: '暂存确认',
    help: '勾选后可以暂存；恢复草稿时这一步仍会保留。',
    public: true,
    category: 'hold',
    kind: 'checkbox',
    required: true,
    scanOptions: [true, false],
  },
];

export const PERSONAL_FIELDS = [
  {
    id: 'privateCode',
    label: '个人验证码',
    help: '仅送到当前本人使用的辅助席，不进入公开投影。',
    public: false,
    category: 'private',
    kind: 'text',
    required: false,
    secret: true,
    scanOptions: ['P-01', 'P-02', 'P-03'],
  },
];

export const ALL_FIELDS = [...FIELDS, ...PERSONAL_FIELDS];

export function fieldById(id) {
  return ALL_FIELDS.find((f) => f.id === id) || null;
}

export function isRelevant(field, values) {
  return typeof field.relevant === 'function' ? field.relevant(values) : true;
}

export function relevantPublicFields(values) {
  return FIELDS.filter((f) => f.public && isRelevant(f, values));
}

export function optionLabel(field, value) {
  if (field.kind === 'checkbox') return value ? '已勾选' : '未勾选';
  const opt = (field.options || []).find((o) => o.value === value);
  return opt ? opt.label : String(value);
}

// Basic per-field validation. Returns null when valid, or a Chinese message
// used verbatim as the error-link / live-region text.
export function validateField(field, values) {
  const value = values[field.id];
  if (field.kind === 'checkbox') {
    if (field.required && value !== true) return `请勾选“${field.label}”。`;
    return null;
  }
  const text = typeof value === 'string' ? value.trim() : '';
  if (field.required && text === '') return `请填写“${field.label}”。`;
  if (field.id === 'contact' && text !== '' && !/[\d@]/.test(text)) {
    return '联系方式需包含数字或邮箱符号。';
  }
  return null;
}
