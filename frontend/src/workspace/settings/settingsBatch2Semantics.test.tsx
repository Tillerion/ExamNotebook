// @vitest-environment jsdom
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, describe, expect, test, vi } from "vitest"

const roots: Root[] = []
;(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true

afterEach(() => {
  while (roots.length) {
    const r = roots.pop()
    act(() => r?.unmount())
  }
  document.body.innerHTML = ""
  vi.resetModules()
  vi.restoreAllMocks()
})

function mount(node: React.ReactNode): HTMLDivElement {
  const host = document.createElement("div")
  host.className = "sn-workspace"
  document.body.appendChild(host)
  const root = createRoot(host)
  roots.push(root)
  act(() => {
    root.render(node)
  })
  return host
}

async function flushPromises() {
  for (let i = 0; i < 6; i++) {
    await act(async () => {
      await Promise.resolve()
    })
  }
}

describe("Batch 2 settings control semantics (item:133 2B/2C)", () => {
  test("ObsidianSyncDialog uses SelectDropdown, keeps multi-select modules & copy-originals as checkboxes, and SettingSwitch for autoSync", async () => {
    vi.doMock("../obsidian/obsidianApi", () => ({
      listObsidianVaults: vi.fn(async () => ({
        vaults: [
          {
            id: "v-1",
            name: "StudyVault",
            root_path: "F:\\MockVault",
            default_sync_subdir: "ExamNotebook",
            enabled: true,
            exists: true,
            is_obsidian_vault: true,
            note_count: 12,
            bound_courses_count: 1,
          },
        ],
      })),
      getCourseObsidianBinding: vi.fn(async () => ({
        binding: null,
        sync_module_labels: {
          notes: "课程笔记",
          mistakes: "错题本",
        },
        default_sync_modules: {
          notes: true,
          mistakes: true,
        },
      })),
      previewCourseObsidianSync: vi.fn(),
      runCourseObsidianSync: vi.fn(),
      upsertCourseObsidianBinding: vi.fn(),
    }))

    const { ObsidianSyncDialog } = await import("../obsidian/ObsidianSyncDialog")
    const host = mount(
      <ObsidianSyncDialog notebookId="nb-1" notebookTitle="高等数学" onClose={() => {}} />,
    )
    await flushPromises()

    // Vault selector is a custom SelectDropdown combobox (no native <select>)
    expect(host.querySelector("select")).toBeNull()
    const vaultTrigger = host.querySelector('[data-testid="obsidian-sync-vault-select"]')
    expect(vaultTrigger?.getAttribute("role")).toBe("combobox")

    // Multi-select module list items remain semantic checkboxes (NOT role=switch)
    const modNotes = host.querySelector<HTMLInputElement>('[data-testid="obsidian-sync-mod-notes"]')!
    expect(modNotes.type).toBe("checkbox")
    expect(modNotes.getAttribute("role")).toBeNull()

    // Explicit file-copy consent remains semantic checkbox (NOT role=switch)
    const copyOrig = host.querySelector<HTMLInputElement>('[data-testid="obsidian-copy-originals-checkbox"]')!
    expect(copyOrig.type).toBe("checkbox")
    expect(copyOrig.getAttribute("role")).toBeNull()

    // Auto-sync boolean preference uses SettingSwitch (role=switch)
    const autoSync = host.querySelector<HTMLInputElement>('[data-testid="obsidian-auto-sync-checkbox"]')!
    expect(autoSync.type).toBe("checkbox")
    expect(autoSync.getAttribute("role")).toBe("switch")
  })

  test("ObsidianMountDialog uses SelectDropdown for vault picker and SettingSwitch for mount enabled toggle", async () => {
    vi.doMock("../obsidian/obsidianApi", () => ({
      listObsidianVaults: vi.fn(async () => ({
        vaults: [
          {
            id: "v-1",
            name: "StudyVault",
            root_path: "F:\\MockVault",
            default_sync_subdir: "ExamNotebook",
            enabled: true,
            exists: true,
            is_obsidian_vault: true,
            note_count: 12,
            bound_courses_count: 0,
          },
        ],
      })),
      getCourseObsidianBinding: vi.fn(async () => ({
        binding: null,
        sync_module_labels: {},
        default_sync_modules: {},
      })),
      getObsidianVaultStructure: vi.fn(async () => ({
        vault_id: "v-1",
        vault_name: "StudyVault",
        folders: ["高等数学"],
        tags: [],
        notes: [],
      })),
      scanCourseObsidianMount: vi.fn(),
      upsertCourseObsidianBinding: vi.fn(),
    }))

    const { ObsidianMountDialog } = await import("../obsidian/ObsidianMountDialog")
    const host = mount(
      <ObsidianMountDialog notebookId="nb-1" notebookTitle="高等数学" onClose={() => {}} />,
    )
    await flushPromises()

    expect(host.querySelector("select")).toBeNull()
    expect(host.querySelector('[data-testid="obsidian-mount-vault-select"]')?.getAttribute("role")).toBe("combobox")
    const mountSwitch = host.querySelector<HTMLInputElement>('[data-testid="obsidian-mount-enabled-checkbox"]')!
    expect(mountSwitch.getAttribute("role")).toBe("switch")
    expect(mountSwitch.checked).toBe(true)
  })

  test("SkillsSettingsPanel uses SettingSwitch for global default and keeps multi-select scopes as checkboxes", async () => {
    vi.doMock("../../cloud/client", () => ({
      remote: false,
      isPersonalCloud: () => false,
    }))
    vi.doMock("./skillsApi", async (importOriginal) => {
      const actual = await importOriginal<typeof import("./skillsApi")>()
      return {
        ...actual,
        listSkills: vi.fn(async () => [
          {
            id: "custom:demo-style",
            slug: "demo-style",
            name: "精炼答疑",
            category: "style" as const,
            description: "简洁直击考点",
            aliases: [],
            scopes: ["chat" as const, "quiz" as const],
            source_kind: "custom" as const,
            source_ref: "",
            base_builtin_id: null,
            warnings: [],
            char_count: 30,
            enabled_global: false,
            markdown: "# 精炼答疑\n\n保持清晰。",
            created_at: "2026-12-28T00:00:00Z",
            updated_at: "2026-12-28T00:00:00Z",
          },
        ]),
      }
    })

    const { SkillsSettingsPanel } = await import("./SkillsSettingsPanel")
    const host = mount(<SkillsSettingsPanel />)
    await flushPromises()

    const customTab = host.querySelector<HTMLButtonElement>('[data-testid="skills-tab-custom"]')!
    act(() => customTab.click())
    await flushPromises()

    const globalSwitch = host.querySelector<HTMLInputElement>('[data-testid="skill-global-switch-demo-style"]')!
    expect(globalSwitch).not.toBeNull()
    expect(globalSwitch.getAttribute("role")).toBe("switch")

    // Open Create modal and verify category uses SelectDropdown while scopes stay semantic checkboxes
    const createBtn = host.querySelector<HTMLButtonElement>('[data-testid="skills-create-btn"]')!
    act(() => createBtn.click())
    await flushPromises()

    expect(host.querySelector("select")).toBeNull()
    expect(host.querySelector('[data-testid="skill-category-select"]')?.getAttribute("role")).toBe("combobox")
    const scopeCheckboxes = host.querySelectorAll<HTMLInputElement>('.sn-skill-scope-checks input[type="checkbox"]')
    expect(scopeCheckboxes.length).toBeGreaterThanOrEqual(4)
    for (const cb of Array.from(scopeCheckboxes)) {
      expect(cb.getAttribute("role")).toBeNull()
    }
  })
})
