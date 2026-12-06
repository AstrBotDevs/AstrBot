import antfu from '@antfu/eslint-config'
import format from 'eslint-plugin-format'

// Prettier owns all layout. `stylistic` must stay off, otherwise two rule sets
// rewrite the same whitespace and fight on every run.
const prettierOptions = {
  semi: true,
  singleQuote: true,
  trailingComma: 'all',
  printWidth: 120,
  tabWidth: 2,
}

// Vue layout rules Prettier owns. They must stay off for the same reason.
const vueLayoutRulesOff = {
  'vue/attributes-order': 'off',
  'vue/block-tag-newline': 'off',
  'vue/first-attribute-linebreak': 'off',
  'vue/html-closing-bracket-newline': 'off',
  'vue/html-closing-bracket-spacing': 'off',
  'vue/html-comment-content-newline': 'off',
  'vue/html-comment-content-spacing': 'off',
  'vue/html-comment-indent': 'off',
  'vue/html-indent': 'off',
  'vue/html-quotes': 'off',
  'vue/html-self-closing': 'off',
  'vue/max-attributes-per-line': 'off',
  'vue/multiline-html-element-content-newline': 'off',
  'vue/mustache-interpolation-spacing': 'off',
  'vue/new-line-between-multi-line-property': 'off',
  'vue/no-multi-spaces': 'off',
  'vue/no-spaces-around-equal-signs-in-attribute': 'off',
  'vue/padding-line-between-blocks': 'off',
  'vue/padding-line-between-tags': 'off',
  'vue/singleline-html-element-content-newline': 'off',
  'vue/v-slot-style': 'off',
}

export default antfu(
  {
    stylistic: false,
    formatters: {
      // Standalone CSS / SCSS / LESS files
      css: true,
    },
    vue: {
      a11y: true,
      // The vue-level Prettier pass below already formats <style> blocks, so the
      // formatters.css virtual style files would report the same block twice.
      sfcBlocks: { blocks: { styles: false } },
      overrides: {
        ...vueLayoutRulesOff,
        // C1: Vue 3 authoring style
        'vue/component-api-style': ['error', ['script-setup']],
        'vue/multi-word-component-names': 'error',
        'vue/component-name-in-template-casing': ['error', 'PascalCase'],
        // C9: styles must be scoped or module
        'vue/enforce-style-attribute': ['error', { allow: ['scoped', 'module'] }],
        // C1: template first, matching the documented block order
        'vue/block-order': ['error', { order: ['template', 'script', 'style'] }],
        'vue/require-explicit-emits': 'error',
        'vue/define-macros-order': ['error', {
          order: ['defineProps', 'defineEmits'],
          defineExposeLast: true,
        }],
        'vue/html-button-has-type': 'error',
        // C4: no new inline snackbars; existing ones migrate to useToast()
        'vue/no-restricted-syntax': ['warn', {
          selector: 'VElement[name=\'v-snackbar\']',
          message: 'Use useToast() instead of an inline <v-snackbar>.',
        }],
        // Vuetify data tables use `v-slot:item.name`, which this rule reads as a
        // modifier. Vuetify's own slot syntax is not a Vue error.
        'vue/valid-v-slot': 'off',
      },
    },
    typescript: {
      tsconfigPath: 'tsconfig.json',
      // Type-aware rules also cover .vue <script> blocks. This is the slow part of
      // the lint run, so it belongs in pre-push / CI rather than pre-commit.
      filesTypeAware: ['**/*.?([cm])ts', '**/*.?([cm])tsx', '**/*.vue'],
      overrides: {
        'ts/no-explicit-any': 'warn',
        'ts/consistent-type-imports': ['error', { prefer: 'type-imports' }],
        'ts/explicit-function-return-type': ['error', {
          allowExpressions: true,
          allowHigherOrderFunctions: true,
        }],
        'ts/no-non-null-assertion': 'warn',
      },
      overridesTypeAware: {
        'ts/no-floating-promises': 'error',
        'ts/no-misused-promises': 'error',
        'ts/switch-exhaustiveness-check': 'error',
        // The generated API client is untyped at the boundary, so the `no-unsafe-*`
        // family reports thousands of hits that cannot be fixed without retyping the
        // client. Off until the client is typed; revisit then.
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
    ignores: [
      'src/api/generated/**',
      'dist/**',
    ],
  },

  // Prettier for .vue (template + script + style in one pass)
  {
    files: ['src/**/*.vue'],
    plugins: { format },
    rules: {
      'format/prettier': ['error', { parser: 'vue', ...prettierOptions }],
    },
  },

  // Prettier for .ts / .tsx
  {
    files: ['src/**/*.{ts,tsx}'],
    plugins: { format },
    rules: {
      'format/prettier': ['error', { parser: 'typescript', ...prettierOptions }],
    },
  },

  // D1 / D24: layer boundaries and module public surface.
  // Only a file *outside* a module may not deep-import into it. Imports inside the
  // same module stay legal, so the restriction is scoped per source directory.
  // `regex` is used instead of gitignore-style `group` + `!`, because a negated
  // pattern cannot re-include a file whose parent directory is already excluded.
  ...[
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
  ].map(feature => ({
    files: [`src/components/${feature}/**/*.{ts,tsx,vue}`],
    rules: {
      'no-restricted-imports': ['error', {
        patterns: [
          {
            regex: `^@/components/(?!${feature}/)[^/]+/.+`,
            message: 'Import from the module barrel (@/components/<name>), not a deep path.',
          },
        ],
      }],
    },
  })),

  {
    files: ['src/**/*.{ts,tsx,vue}'],
    ignores: ['src/components/**'],
    rules: {
      'no-restricted-imports': ['error', {
        patterns: [
          {
            regex: '^@/components/[^/]+/.+',
            message: 'Import from the module barrel (@/components/<name>), not a deep path.',
          },
        ],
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
      'no-console': ['warn', { allow: ['warn', 'error'] }],
    },
  },

  // D18: named exports in .ts modules. A .vue file's compiled default export is unaffected.
  {
    files: ['src/**/*.ts'],
    rules: {
      'no-restricted-syntax': ['error', {
        selector: 'ExportDefaultDeclaration',
        message: 'Use named exports in .ts modules.',
      }],
    },
  },

  // D1: L1 must not depend on L2 / L3 / L4 / stores
  {
    files: ['src/components/ui/**/*'],
    rules: {
      'no-restricted-imports': ['error', {
        patterns: [
          {
            regex: '^@/components/(shared|folder|[^/]+)(/|$)',
            message: 'L1 must not import L2 or L3.',
          },
          { regex: '^@/views(/|$)', message: 'L1 must not import L4.' },
          { regex: '^@/stores(/|$)', message: 'L1 must not import stores.' },
        ],
      }],
    },
  },
)
