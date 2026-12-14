import { lazy, Suspense } from "react"
import { createRoot } from "react-dom/client"

const isPlayground =
  typeof window !== "undefined" &&
  window.location.pathname.startsWith("/playground/genui")

const WorkspacePage = lazy(() => import("./workspace/WorkspacePage"))
const GenUiPlayground = lazy(() => import("./playground/GenUiPlayground"))

createRoot(document.getElementById("root")!).render(
  <Suspense fallback={<p role="status">正在加载 ExamNotebook…</p>}>
    {isPlayground ? <GenUiPlayground /> : <WorkspacePage />}
  </Suspense>,
)
