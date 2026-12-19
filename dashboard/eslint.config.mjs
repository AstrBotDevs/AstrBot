import antfu from '@antfu/eslint-config';
import prettier from 'eslint-config-prettier';

const FEATURES = [
  'chat',
  'config',
  'conversation',
  'extension',
  'folder',
  'onboarding',
  'overview',
  'platform',
  'plugins',
  'provider',
  'shared',
  'subagent',
];

export default antfu(
  {
    stylistic: false,
    vue: {
      a11y: true,
      overrides: {
        'vue/multi-word-component-names': 'error',
        'vue/enforce-style-attribute': ['error', { allow: ['scoped', 'module'] }],
        'vue/no-restricted-syntax': [
          'warn',
          {
            selector: "VElement[name='v-snackbar']",
            message: 'Use useToast() instead of an inline <v-snackbar>.',
          },
        ],
        // 使用 Vuetify 的 #item.name 插槽语法时确实需要保留此项
        'vue/valid-v-slot': 'off',
      },
    },
    typescript: {
      tsconfigPath: 'tsconfig.json',
      filesTypeAware: ['**/*.?([cm])ts', '**/*.?([cm])tsx', '**/*.vue'],
      overrides: {
        'ts/no-explicit-any': 'warn',
        'ts/no-non-null-assertion': 'warn',
      },
      overridesTypeAware: {
        // 保留核心 no-unsafe-* 检查以发挥 Type-Aware 价值，仅放宽过于严苛的布尔判断
        'ts/strict-boolean-expressions': 'off',
        'ts/promise-function-async': 'off',
      },
    },
    ignores: ['src/api/generated/**'],
  },

  ...FEATURES.map((feature) => ({
    files: [`src/components/${feature}/**/*.{ts,tsx,vue}`],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              regex: `^@/components/(?!${feature}/)[^/]+/.+`,
              message: 'Import from the module barrel (@/components/<name>), not a deep path.',
            },
          ],
        },
      ],
    },
  })),

  {
    files: ['src/**/*.{ts,tsx,vue}'],
    ignores: ['src/components/**'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              regex: '^@/components/[^/]+/.+',
              message: 'Import from the module barrel (@/components/<name>), not a deep path.',
            },
          ],
        },
      ],
    },
  },

  {
    files: ['src/**/*.{ts,tsx,vue}'],
    rules: {
      'no-restricted-properties': [
        'error',
        {
          object: 'window',
          property: 'confirm',
          message: 'Use useConfirmDialog() instead of window.confirm.',
        },
      ],
      'max-lines': ['warn', { max: 500, skipBlankLines: true, skipComments: true }],
      complexity: ['warn', 15],
    },
  },

  {
    files: ['src/**/*.ts'],
    rules: {
      'no-restricted-syntax': [
        'error',
        {
          selector: 'ExportDefaultDeclaration',
          message: 'Use named exports in .ts modules.',
        },
      ],
    },
  },

  {
    files: ['src/components/ui/**/*'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            { regex: '^@/components/(shared|folder|[^/]+)(/|$)', message: 'L1 must not import L2 or L3.' },
            { regex: '^@/views(/|$)', message: 'L1 must not import L4.' },
            { regex: '^@/stores(/|$)', message: 'L1 must not import stores.' },
          ],
        },
      ],
    },
  },

  prettier,
);
