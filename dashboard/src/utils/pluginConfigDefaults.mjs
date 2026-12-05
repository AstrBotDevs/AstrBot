const CONFIG_TYPE_DEFAULTS = Object.freeze({
  int: 0,
  float: 0,
  bool: false,
  string: "",
  text: "",
  list: [],
  file: [],
  object: {},
  template_list: [],
  dict: {},
});

const resolveDefaultValue = (itemMeta) => {
  if (!itemMeta || typeof itemMeta !== "object") {
    return undefined;
  }
  if (Object.prototype.hasOwnProperty.call(itemMeta, "default")) {
    return itemMeta.default;
  }
  return CONFIG_TYPE_DEFAULTS[itemMeta.type];
};

export const cloneConfigDefault = (value) =>
  value === undefined ? undefined : JSON.parse(JSON.stringify(value));

const hasExplicitDefault = (meta) =>
  Object.prototype.hasOwnProperty.call(meta, "default");

/**
 * Resolves the default value of one template item.
 *
 * An explicit `default` always wins, including on `object` items: an object
 * default is only derived from its child items when the schema does not define
 * one. Collection defaults are deep-cloned so callers never share the mutable
 * arrays/objects declared in the schema or the shared type defaults.
 *
 * Args:
 *   meta: The item metadata of a template schema.
 *
 * Returns:
 *   The default value, or undefined when the item has no usable type.
 */
export const getTemplateItemDefault = (meta) => {
  if (!meta || !meta.type) {
    return undefined;
  }
  if (meta.type === "object" && !hasExplicitDefault(meta)) {
    return getTemplateDefaults(meta.items || {});
  }
  return cloneConfigDefault(
    hasExplicitDefault(meta) ? meta.default : CONFIG_TYPE_DEFAULTS[meta.type],
  );
};

/**
 * Builds the merged default object of one template entry's items.
 *
 * Args:
 *   itemsMeta: The `items` map of a template schema.
 *
 * Returns:
 *   A new object mapping every item key to its default value.
 */
export const getTemplateDefaults = (itemsMeta = {}) => {
  const defaults = {};
  for (const [key, meta] of Object.entries(itemsMeta)) {
    if (!meta || !meta.type) {
      continue;
    }
    defaults[key] = getTemplateItemDefault(meta);
  }
  return defaults;
};

export const getTemplateEntryDefaults = (template, templateKey) => ({
  __template_key: templateKey,
  ...getTemplateDefaults(template?.items || {}),
});

const configValuesEqual = (currentValue, defaultValue) => {
  if (Object.is(currentValue, defaultValue)) {
    return true;
  }
  if (Array.isArray(currentValue) || Array.isArray(defaultValue)) {
    return (
      Array.isArray(currentValue) &&
      Array.isArray(defaultValue) &&
      currentValue.length === defaultValue.length &&
      currentValue.every((value, index) =>
        configValuesEqual(value, defaultValue[index]),
      )
    );
  }
  if (
    currentValue &&
    defaultValue &&
    typeof currentValue === "object" &&
    typeof defaultValue === "object"
  ) {
    const currentKeys = Object.keys(currentValue);
    const defaultKeys = Object.keys(defaultValue);
    return (
      currentKeys.length === defaultKeys.length &&
      currentKeys.every(
        (key) =>
          Object.prototype.hasOwnProperty.call(defaultValue, key) &&
          configValuesEqual(currentValue[key], defaultValue[key]),
      )
    );
  }
  return false;
};

export const isPluginConfigValueModified = (value, itemMeta) => {
  const defaultValue = resolveDefaultValue(itemMeta);
  return defaultValue !== undefined && !configValuesEqual(value, defaultValue);
};

export const getPluginConfigDefaultValue = (itemMeta) =>
  cloneConfigDefault(resolveDefaultValue(itemMeta));
