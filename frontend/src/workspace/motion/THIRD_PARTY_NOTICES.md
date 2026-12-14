# Third-Party Interaction & Motion Notices

ExamNotebook's interactive micro-motion primitives, custom controls, and scenario-based loaders adapt source code and interaction state machines from the following MIT-licensed open-source projects:

## 1. UI Moments (`guanmo-ai/ui-moments`)

- Source: https://github.com/guanmo-ai/ui-moments
- Gallery: https://guanmo-ai.github.io/ui-moments/
- Adapted items:
  - `gallery/originals/interaction.css` & `interaction.mjs` (press/return easing, damped spring, rubber-band helper)
  - `gallery/originals/inputs.html` (`notch-slider`, `chip-input`, `plan-picker`, `stroke-checklist`, `strength-meter` visibility eye toggle)
  - `gallery/originals/actions.html` (`copy-morph`, `paper-plane`, `download-ring`, `code-shake` micro-feedback)
  - `gallery/originals/index.html` (`ink-switch`, `hold-confirm`, `odometer-stepper`, `leaf-tabs` sliding indicator)
  - `gallery/originals/color.html` (`hue-orbit`)
  - `gallery/originals/gestures.html` (`step-track`)
  - `gallery/loaders/originals.mjs` & `motifs.mjs` (`tide-ring`, `dot-field`, `paper-fold`, `draft-card`)

```text
MIT License

Copyright (c) 2026 guanmo-ai

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## 2. Fluent UI React Interaction Patterns (`microsoft/fluentui`)

- Source reference via UI Moments (`gallery/fluent-ui/`): `TagPicker`, `SwatchPicker`, `SplitButton`, `Checkbox` (tri-state), `Toast`
- License: MIT License (`Copyright (c) Microsoft Corporation`)

## 3. Meta Astryx Interaction Patterns (`meta/astryx`)

- Source reference via UI Moments (`gallery/astryx/`): `ChatReasoning`, `ChatLayoutScrollButton`, `PowerSearch`, `Tokenizer`, `SelectableCardGroup`, `CircularProgress`
- License: MIT License (`Copyright (c) 2026 Meta Platforms, Inc.`)
