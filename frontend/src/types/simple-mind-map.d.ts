declare module "simple-mind-map" {
  export interface SimpleMindMapInstance {
    addPlugin: (plugin: unknown) => void
    view: {
      x:number
      y:number
      transform:()=>void
      scale?: number
      enlarge: () => void
      narrow: () => void
      fit: (callback?: () => void, isNotLimitInCanvas?: boolean, padding?: number) => void
      reset: () => void
      setScale?: (scale: number) => void
    }
    doExport?: {
      svg: (name?: string) => Promise<string>
      png: (name?: string, transparent?: boolean) => Promise<string>
    }
    doExportXMind?: {
      xmind: (data: unknown, name?: string) => Promise<Blob>
    }
    rainbowLines?: {
      updateRainLinesConfig: (config: { open: boolean; colorsList?: string[] }) => void
    }
    setLayout: (layout: string) => void
    setThemeConfig: (config: Record<string, unknown>, notRender?: boolean) => void
    setData: (data: unknown) => void
    render: (callback?: () => void) => void
    resize: () => void
    export: (type: string, isDownload?: boolean, fileName?: string, ...args: unknown[]) => Promise<string | null>
    on: (event: string, handler: (...args: unknown[]) => void) => void
    off: (event: string, handler: (...args: unknown[]) => void) => void
    destroy: () => void
  }

  export interface SimpleMindMapConstructor {
    new (options: Record<string, unknown>): SimpleMindMapInstance
    usePlugin: (plugin: unknown, opt?: unknown) => SimpleMindMapConstructor
  }

  const MindMap: SimpleMindMapConstructor
  export default MindMap
}

declare module "simple-mind-map/src/plugins/Export.js" {
  const Export: unknown
  export default Export
}

declare module "simple-mind-map/src/plugins/ExportXMind.js" {
  const ExportXMind: unknown
  export default ExportXMind
}

declare module "simple-mind-map/src/plugins/RainbowLines.js" {
  const RainbowLines: unknown
  export default RainbowLines
}

declare module "simple-mind-map/src/plugins/TouchEvent.js" {
  export default class TouchPlugin {
    mindMap:{el:HTMLElement}
    onTouchstart:(e:TouchEvent)=>void
    onTouchmove:(e:TouchEvent)=>void
    onTouchend:(e:TouchEvent)=>void
    onTouchcancel:(e:TouchEvent)=>void
  }
}
