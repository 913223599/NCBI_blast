/**
 * 前端应用元信息单一来源
 * 编译期直接由 vite.config.ts 从根目录 version.json 注入，零硬编码版本号。
 */
export const APP_NAME: string =
  typeof __APP_NAME__ === 'string' && __APP_NAME__ ? __APP_NAME__ : 'NCBI Bio-Station'

export const APP_VERSION: string =
  typeof __APP_VERSION__ === 'string' && __APP_VERSION__ ? __APP_VERSION__ : '0.0.0-dev'
