import { createApp } from 'vue'
import 'vant/lib/index.css'
import './style.css'
import App from './App.vue'
import { installMobileKeyboardGuard } from './mobileKeyboard'
import { startVersionChecks } from './version'

createApp(App).mount('#app')
installMobileKeyboardGuard()
startVersionChecks()
