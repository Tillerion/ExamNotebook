import { Access } from "./cloud/Access"
import { bindWorkspaceLifetime, remote } from "./cloud/client"
import { lazy, Suspense } from "react"
import { createRoot } from "react-dom/client"

bindWorkspaceLifetime()
// Cancel only the browser's file navigation. Workspace and source drop zones still receive the events.
function preventFileNavigation(event: DragEvent) {
  if (event.dataTransfer?.types.includes("Files")) event.preventDefault()
}
window.addEventListener("dragover", preventFileNavigation, true)
window.addEventListener("drop", preventFileNavigation, true)

const isPlayground =
  typeof window !== "undefined" &&
  window.location.pathname.startsWith("/playground/genui")

const WorkspacePage = lazy(() => import("./workspace/WorkspacePage"))
const GenUiPlayground = lazy(() => import("./playground/GenUiPlayground"))

createRoot(document.getElementById("root")!).render(
  <Access><Suspense fallback={<p role="status">正在加载 ExamNotebook…</p>}>
    {!remote && isPlayground ? <GenUiPlayground /> : <WorkspacePage />}
  </Suspense></Access>,
)

if (import.meta.env.PROD && window.isSecureContext && "serviceWorker" in navigator &&
    !Reflect.get(window,"chrome")?.webview && !isPlayground) {
  void navigator.serviceWorker.register("/sw.js",{updateViaCache:"none"}).catch(()=>{
    document.documentElement.dataset.offlineUnavailable="true"
  })
}
