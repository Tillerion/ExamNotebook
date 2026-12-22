export default class QRCode {
  constructor(version: number, errorCorrection: number)
  addData(text: string): void
  make(): void
  getModuleCount(): number
  isDark(row: number, column: number): boolean
}
