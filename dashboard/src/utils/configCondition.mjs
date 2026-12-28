// 配置项 `condition` 可见性求值。
//
// 设计目标：在保持旧语义（原始值 = 严格相等）的前提下，补充“为空 / 非空”与
// “多值匹配”运算符，使插件能在某项留空或仅在若干模式下自动显示依赖配置项。
//
// `condition` 形如：
//   { "other_key": <原始值> }                  // 旧写法：other_key 严格等于该值才显示
//   { "other_key": { "empty": true } }         // other_key 为空时才显示
//   { "other_key": { "notEmpty": true } }      // other_key 非空时才显示
//   { "other_key": { "empty": false } }        // 等价于 { "notEmpty": true }
//   { "other_key": { "in": ["a", "b"] } }      // other_key 等于任一候选值才显示
//   { "other_key": { "notIn": ["a", "b"] } }   // other_key 不等于任一候选值才显示
//
// 运算符对象必须是“恰好单一合法运算符键”的形状：empty / notEmpty 的值为布尔，
// in / notIn 的值为数组。带其它键或值类型不符的对象一律按字面值走深度相等，避免与
// 真实配置值混淆。裸数组仍按字面值深度相等处理，不改成成员判断，以保持 list 类型配置
// 项旧条件的向后兼容。
//
// 求值结果决定配置项（或整个 section）是否在面板中显示，仅影响 UI，不改变保存值。

/**
 * 判断配置值是否视为“空”。
 * 覆盖：undefined / null / 空字符串 / 空数组 / 空对象。
 * 注意：数字 0、布尔 false 不视为空，避免误隐依赖它们的配置项。
 *
 * @param {*} value
 * @returns {boolean}
 */
export function isConfigValueEmpty(value) {
  return (
    value === undefined ||
    value === null ||
    value === '' ||
    (Array.isArray(value) && value.length === 0) ||
    (typeof value === 'object' && Object.keys(value).length === 0)
  )
}

/**
 * 递归深度相等：对象按键集合比较（顺序无关），数组按元素顺序比较（顺序有意义）。
 * 用于 condition 字面值对象的判定。
 *
 * @param {*} a
 * @param {*} b
 * @returns {boolean}
 */
export function deepEqual(a, b) {
  if (a === b) {
    return true
  }
  if (a === null || b === null || typeof a !== 'object' || typeof b !== 'object') {
    return false
  }
  if (Array.isArray(a) !== Array.isArray(b)) {
    return false
  }
  if (Array.isArray(a)) {
    if (a.length !== b.length) {
      return false
    }
    for (let i = 0; i < a.length; i++) {
      if (!deepEqual(a[i], b[i])) {
        return false
      }
    }
    return true
  }
  const keysA = Object.keys(a)
  if (keysA.length !== Object.keys(b).length) {
    return false
  }
  for (const key of keysA) {
    if (!Object.prototype.hasOwnProperty.call(b, key)) {
      return false
    }
    if (!deepEqual(a[key], b[key])) {
      return false
    }
  }
  return true
}

const OPERATOR_OPERAND_VALIDATORS = {
  empty: (value) => typeof value === 'boolean',
  notEmpty: (value) => typeof value === 'boolean',
  in: (value) => Array.isArray(value),
  notIn: (value) => Array.isArray(value),
}

/**
 * 判定 expected 是否为“运算符对象”。
 *
 * 仅当对象**恰好**包含一个合法运算符键且操作数类型正确时，才视为运算符：
 * empty / notEmpty 为布尔，in / notIn 为数组；其余对象（含额外键、值类型不符、
 * 数组、空对象）一律当作字面配置值走深度相等。
 *
 * @param {*} expected
 * @returns {boolean}
 */
export function isOperatorObject(expected) {
  if (expected === null || typeof expected !== 'object' || Array.isArray(expected)) {
    return false
  }
  const keys = Object.keys(expected)
  if (keys.length !== 1) {
    return false
  }
  const key = keys[0]
  if (!Object.prototype.hasOwnProperty.call(OPERATOR_OPERAND_VALIDATORS, key)) {
    return false
  }
  return OPERATOR_OPERAND_VALIDATORS[key](expected[key])
}

/**
 * 判断 actualValue 是否等于某个候选值：原始值严格相等，对象 / 数组走深度相等。
 *
 * @param {*} actualValue
 * @param {*} candidate
 * @returns {boolean}
 */
function matchesCandidate(actualValue, candidate) {
  if (candidate !== null && typeof candidate === 'object') {
    return deepEqual(actualValue, candidate)
  }
  return actualValue === candidate
}

/**
 * 判断单条 condition 规则是否成立。
 *
 * - expected 为原始值（非对象）：保持旧语义，actualValue 必须严格相等。
 * - expected 为“运算符对象”：
 *   - empty / notEmpty：按 isConfigValueEmpty 求值；
 *   - in / notIn：actualValue 是否等于候选数组中的任意一个值（原始值严格相等，
 *     对象 / 数组深度相等），notIn 取反。
 * - 其它对象 / 数组：退回深度相等（对象键序无关、数组序有意义），避免误显/误隐。
 *
 * @param {*} actualValue 配置中实际取到的值（缺路径时为 undefined）
 * @param {*} expected condition 中声明的值或运算符对象
 * @returns {boolean}
 */
export function conditionRuleMatches(actualValue, expected) {
  if (typeof expected !== 'object' || expected === null) {
    return actualValue === expected
  }
  if (isOperatorObject(expected)) {
    const [[operator, operand]] = Object.entries(expected)
    if (operator === 'empty') {
      return operand ? isConfigValueEmpty(actualValue) : !isConfigValueEmpty(actualValue)
    }
    if (operator === 'notEmpty') {
      return operand ? !isConfigValueEmpty(actualValue) : isConfigValueEmpty(actualValue)
    }
    const matched = operand.some((candidate) => matchesCandidate(actualValue, candidate))
    return operator === 'in' ? matched : !matched
  }
  // 字面对象 / 数组：深度相等（对象键序无关，数组序有意义）
  return deepEqual(actualValue, expected)
}

/**
 * 判断整组 condition 是否满足（全部规则成立才显示）。
 *
 * @param {Object|undefined} condition condition 声明对象
 * @param {(key: string) => *} resolveValue 按配置键解析实际值的回调
 * @returns {boolean}
 */
export function evaluateCondition(condition, resolveValue) {
  if (!condition) {
    return true
  }
  for (const [key, expected] of Object.entries(condition)) {
    if (!conditionRuleMatches(resolveValue(key), expected)) {
      return false
    }
  }
  return true
}