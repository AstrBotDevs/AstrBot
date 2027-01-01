/**
 * I18n TypeScript Type Definitions - Auto-generated from JSON
 * 国际化类型定义，从JSON文件自动推断，确保类型安全且自动同步
 */

// 从实际的翻译数据推断完整的翻译结构类型
import type { Locale, Translations } from './translations';

export type TranslationSchema = Translations;

// TypeScript 助手：递归提取嵌套键路径
type NestedKeyOf<T> = T extends object 
  ? {
      [K in keyof T & string]: T[K] extends object
        ? `${K}` | `${K}.${NestedKeyOf<T[K]>}`
        : `${K}`
    }[keyof T & string]
  : never;

// 自动推断的翻译键联合类型 - 包含所有有效的点分隔键路径
export type TranslationKey = NestedKeyOf<TranslationSchema>;

// 语言环境类型 - 从可用语言加载器推断
export type { Locale } from './translations';

// 翻译函数类型
export type TranslationFunction = {
  (key: TranslationKey): string;
  (key: TranslationKey, params: Record<string, string | number>): string;
};
