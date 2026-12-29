<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { Icon as VanIcon } from 'vant'
import { api, apiRoot, setToken } from './api'
import { fundApi, saveFundSession, type FundUserProfile } from './fundApi'

const emit = defineEmits<{ loggedIn: [role: 'stock' | 'fund', user?: FundUserProfile] }>()
defineProps<{ message: string }>()

const initialMode = location.hash.slice(1) === '/fund' ? 'account' : 'quick'
const mode = ref<'quick' | 'account'>(initialMode)
const registering = ref(false)

const password = ref('')
const phone = ref('')
const accountPassword = ref('')
const confirmPassword = ref('')
const nickname = ref('')
const template = ref<'77' | 'deep_swing_25' | '77_let_run' | 'grid' | 'conservative' | 'blank'>('77')
const reveal = ref(false)
const busy = ref(false)
const error = ref('')
const connection = ref<'loading' | 'online' | 'offline'>(apiRoot ? 'loading' : 'offline')

async function connect() {
  connection.value = 'loading'
  try {
    await api('/health')
    connection.value = 'online'
  } catch {
    connection.value = 'offline'
  }
}

async function loginQuick() {
  if (!password.value || busy.value || !apiRoot) return
  busy.value = true
  error.value = ''
  try {
    const data = await api<{ access_token: string; role?: 'stock' | 'fund'; user?: FundUserProfile }>('/auth/login', 'POST', {
      password: password.value,
    })
    if (!data.access_token) throw Error('登录响应异常，请检查服务配置')
    setToken(data.access_token)
    password.value = ''
    const nextRole = data.role === 'fund' ? 'fund' : 'stock'
    if (nextRole === 'fund') {
      saveFundSession(data.access_token, data.user)
    }
    emit('loggedIn', nextRole, data.user)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

async function submitAccount() {
  if (busy.value || !apiRoot) return
  if (!/^1[3-9]\d{9}$/.test(phone.value.trim())) {
    error.value = '请输入 11 位手机号'
    return
  }
  if (registering.value) {
    if (accountPassword.value.length < 4) {
      error.value = '密码至少 4 位'
      return
    }
    if (accountPassword.value !== confirmPassword.value) {
      error.value = '两次输入的密码不一致'
      return
    }
  }
  busy.value = true
  error.value = ''
  try {
    const data = registering.value
      ? await fundApi.register({
          phone: phone.value.trim(),
          password: accountPassword.value,
          nickname: nickname.value.trim(),
          template: template.value,
        })
      : await fundApi.login({
          phone: phone.value.trim(),
          password: accountPassword.value,
        })
    if (!data.access_token) throw Error('登录响应异常')
    setToken(data.access_token)
    saveFundSession(data.access_token, data.user)
    accountPassword.value = ''
    confirmPassword.value = ''
    emit('loggedIn', 'fund', data.user)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}

function switchMode(next: 'quick' | 'account') {
  mode.value = next
  registering.value = false
  error.value = ''
}

onMounted(() => {
  if (apiRoot) void connect()
})
</script>

<template>
  <div class="loginLayout">
    <aside class="instrument">
      <div class="instrumentHead"><span class="lightDot"></span>持仓日线监控</div>
      <div class="scope" aria-hidden="true">
        <div class="sweep"></div>
        <div class="axisX"></div>
        <div class="axisY"></div>
        <i></i><b></b>
      </div>
      <div class="instrumentFoot">
        <span class="big">持仓雷达</span>
        <p>查看持仓走势，以及相对强弱指标（RSI）与个人基金纪律提醒。</p>
      </div>
    </aside>
    <section class="loginPanel">
      <div class="loginIcon"><van-icon aria-hidden="true" name="manager-o" /></div>
      <h1>{{ mode === 'quick' ? '登录工作台' : registering ? '创建基金账号' : '基金账号登录' }}</h1>
      <p class="lead">
        {{
          mode === 'quick'
            ? '使用管理员密码查看和管理你的持仓。'
            : registering
              ? '使用手机号设置密码，自动保持 30 天免重复登录。'
              : '手机号登录后自动缓存 30 天，刷新无需重输密码。'
        }}
      </p>

      <div class="seg loginModeSeg">
        <button type="button" :class="{ chosen: mode === 'quick' }" @click="switchMode('quick')">密码入口</button>
        <button type="button" :class="{ chosen: mode === 'account' }" @click="switchMode('account')">基金账号</button>
      </div>

      <p v-if="message" role="status" class="notice">{{ message }}</p>

      <!-- 默认密码入口（兼容原有管理员密码 & 基金快捷密码 & 自动化测试） -->
      <form v-if="mode === 'quick'" @submit.prevent="loginQuick">
        <label for="pwd">管理员密码</label>
        <div class="passwrap">
          <input
            id="pwd"
            v-model="password"
            :type="reveal ? 'text' : 'password'"
            required
            :disabled="!apiRoot"
            autocomplete="current-password"
            placeholder="请输入密码"
          />
          <button
            type="button"
            :aria-label="reveal ? '隐藏密码' : '显示密码'"
            :aria-pressed="reveal"
            @click="reveal = !reveal"
          >
            <van-icon aria-hidden="true" :name="reveal ? 'closed-eye' : 'eye-o'" />
          </button>
        </div>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <button class="primary wide" :disabled="busy || !apiRoot">
          {{ busy ? '正在登录…' : '登录' }} <van-icon aria-hidden="true" name="arrow" />
        </button>
      </form>

      <!-- 手机号 + 密码（基金多用户登录 / 按需展开注册） -->
      <form v-else @submit.prevent="submitAccount">
        <label for="fund-phone">手机号</label>
        <input
          id="fund-phone"
          v-model.trim="phone"
          type="tel"
          inputmode="numeric"
          maxlength="11"
          required
          :disabled="!apiRoot"
          autocomplete="username"
          placeholder="请输入 11 位手机号"
          class="loginField"
        />
        <label for="fund-pwd">登录密码</label>
        <div class="passwrap">
          <input
            id="fund-pwd"
            v-model="accountPassword"
            :type="reveal ? 'text' : 'password'"
            required
            :disabled="!apiRoot"
            :autocomplete="registering ? 'new-password' : 'current-password'"
            :placeholder="registering ? '请设置至少 4 位密码' : '请输入密码'"
          />
          <button
            type="button"
            :aria-label="reveal ? '隐藏密码' : '显示密码'"
            :aria-pressed="reveal"
            @click="reveal = !reveal"
          >
            <van-icon aria-hidden="true" :name="reveal ? 'closed-eye' : 'eye-o'" />
          </button>
        </div>

        <template v-if="registering">
          <label for="fund-pwd2">确认密码</label>
          <input
            id="fund-pwd2"
            v-model="confirmPassword"
            :type="reveal ? 'text' : 'password'"
            required
            autocomplete="new-password"
            placeholder="再次输入密码"
            class="loginField"
          />
          <div class="formRow">
            <label>
              昵称 <small>选填</small>
              <input v-model="nickname" maxlength="30" placeholder="怎么称呼你" />
            </label>
            <label>
              初始纪律模板
              <select v-model="template">
                <option value="77">77 纪律标准（稳健通用）</option>
                <option value="deep_swing_25">深跌波段 25%（跌≥4%补·不小卖·高波科技）</option>
                <option value="77_let_run">77 放飞版（只卖≥4%大涨）</option>
                <option value="grid">均分网格</option>
                <option value="conservative">保守早止盈</option>
                <option value="blank">空白自定义</option>
              </select>
            </label>
          </div>
        </template>

        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <button class="primary wide" :disabled="busy || !apiRoot">
          {{ busy ? '请稍候…' : registering ? '完成注册并登录' : '登录基金工作台' }}
          <van-icon aria-hidden="true" name="arrow" />
        </button>

        <div class="loginSwitchRow">
          <button
            type="button"
            class="quietRegisterLink"
            @click="
              registering = !registering;
              error = ''
            "
          >
            {{ registering ? '已有账号？直接登录' : '新用户？注册个人账号' }}
          </button>
          <span class="loginSwitchSep" aria-hidden="true">·</span>
          <a class="quietRegisterLink" href="./quickstart/?from=app">
            3 分钟快速上手指南 ↗
          </a>
        </div>
      </form>

      <div class="connection">
        <i class="dot" :class="{ good: connection === 'online' }"></i>
        {{
          !apiRoot
            ? '尚未配置线上后端'
            : connection === 'loading'
              ? '正在连接服务'
              : connection === 'online'
                ? '后端已连接'
                : '后端未连接'
        }}
        <button v-if="apiRoot && connection === 'offline'" class="linkBtn" @click="connect">重试</button>
      </div>
      <p v-if="!apiRoot" class="configMsg">
        请让管理员连接行情服务后重新发布网页。
      </p>
    </section>
  </div>
</template>
