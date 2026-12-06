import antfu from '@antfu/eslint-config'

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
]

export default antfu(
  {
    stylistic: false,
    vue: {
      a11y: true,
      overrides: {
        'vue/component-api-style': ['error', ['script-setup']],
        'vue/multi-word-component-names': 'error',
        'vue/enforce-style-attribute': ['error', { allow: ['scoped', 'module'] }],
        'vue/block-order': ['error', { order: ['template', 'script', 'style'] }],
        'vue/require-explicit-emits': 'error',
        'vue/define-macros-order': ['error', { order: ['defineProps', 'defineEmits'], defineExposeLast: true }],
        'vue/html-button-has-type': 'error',
        'vue/no-restricted-syntax': ['warn', {
          selector: 'VElement[name=\'v-snackbar\']',
          message: 'Use useToast() instead of an inline <v-snackbar>.',
        }],
        'vue/valid-v-slot': 'off',
        'vue/attributes-order': 'off',
        'vue/first-attribute-linebreak': 'off',
        'vue/html-closing-bracket-newline': 'off',
        'vue/html-closing-bracket-spacing': 'off',
        'vue/html-indent': 'off',
        'vue/html-quotes': 'off',
        'vue/html-self-closing': 'off',
        'vue/multiline-html-element-content-newline': 'off',
        'vue/mustache-interpolation-spacing': 'off',
        'vue/no-multi-spaces': 'off',
        'vue/no-spaces-around-equal-signs-in-attribute': 'off',
        'vue/singleline-html-element-content-newline': 'off',
        'vue/v-slot-style': 'off',
      },
    },
    typescript: {
      tsconfigPath: 'tsconfig.json',
      filesTypeAware: ['**/*.?([cm])ts', '**/*.?([cm])tsx', '**/*.vue'],
      overrides: {
        'ts/no-explicit-any': 'warn',
        'ts/explicit-function-return-type': ['error', { allowExpressions: true, allowHigherOrderFunctions: true }],
        'ts/no-non-null-assertion': 'warn',
      },
      overridesTypeAware: {
        'ts/no-floating-promises': 'error',
        'ts/no-misused-promises': 'error',
        'ts/switch-exhaustiveness-check': 'error',
        'ts/no-unsafe-assignment': 'off',
        'ts/no-unsafe-argument': 'off',
        'ts/no-unsafe-call': 'off',
        'ts/no-unsafe-member-access': 'off',
        'ts/no-unsafe-return': 'off',
        'ts/no-unsafe-type-assertion': 'off',
        'ts/strict-boolean-expressions': 'off',
        'ts/promise-function-async': 'off',
        'ts/no-unnecessary-type-assertion': 'off',
      },
    },
    ignores: ['src/api/generated/**', 'dist/**'],
  },

  ...FEATURES.map(feature => ({
    files: [`src/components/${feature}/**/*.{ts,tsx,vue}`],
    rules: {
      'no-restricted-imports': ['error', {
        patterns: [{
          regex: `^@/components/(?!${feature}/)[^/]+/.+`,
          message: 'Import from the module barrel (@/components/<name>), not a deep path.',
        }],
      }],
    },
  })),

  {
    files: ['src/**/*.{ts,tsx,vue}'],
    ignores: ['src/components/**'],
    rules: {
      'no-restricted-imports': ['error', {
        patterns: [{
          regex: '^@/components/[^/]+/.+',
          message: 'Import from the module barrel (@/components/<name>), not a deep path.',
        }],
      }],
    },
  },

  {
    files: ['src/**/*.{ts,tsx,vue}'],
    rules: {
      'no-restricted-properties': ['error', {
        object: 'window',
        property: 'confirm',
        message: 'Use useConfirmDialog() instead of window.confirm.',
      }],
      'max-lines': ['warn', { max: 300, skipBlankLines: true, skipComments: true }],
      'complexity': ['warn', 10],
    },
  },

  {
    files: ['src/**/*.ts'],
    rules: {
      'no-restricted-syntax': ['error', {
        selector: 'ExportDefaultDeclaration',
        message: 'Use named exports in .ts modules.',
      }],
    },
  },

  {
    files: ['src/components/ui/**/*'],
    rules: {
      'no-restricted-imports': ['error', {
        patterns: [
          { regex: '^@/components/(shared|folder|[^/]+)(/|$)', message: 'L1 must not import L2 or L3.' },
          { regex: '^@/views(/|$)', message: 'L1 must not import L4.' },
          { regex: '^@/stores(/|$)', message: 'L1 must not import stores.' },
        ],
      }],
    },
  },
)
