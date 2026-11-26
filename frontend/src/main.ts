import { createApp } from 'vue'
import { createPinia } from 'pinia'
import zhCn from 'element-plus/dist/locale/zh-cn.mjs'
import ElementPlus from 'element-plus'
import 'element-plus/dist/index.css'
import 'katex/dist/katex.min.css'
import App from './App.vue'
import router from './router'
import './styles/global.css'
import { applyStoredPreferences } from './utils/preferences'

// 挂载前应用本机偏好，避免深色模式先闪白
applyStoredPreferences()

const app = createApp(App)

app.use(createPinia())
app.use(router)
app.use(ElementPlus, { locale: zhCn as any })

app.mount('#app')
