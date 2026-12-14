<template>
  <div class="min-h-screen flex flex-col bg-gradient-to-b from-gray-50 to-white">
    <AppHeader :user="user" :can-pay="feature.payment" :pay-busy="payBusy"
      @login="session.open('login')" @register="session.open('register')"
      @logout="session.signOut" @open-vip="checkout.open" />
    <main class="flex-1 pt-16">
      <div v-if="payNotice || sessionNotice" role="status" class="mx-auto max-w-4xl px-5 pt-4 text-sm text-gray-700">
        <div class="rounded-lg bg-blue-50 px-4 py-3">
          {{ payNotice || sessionNotice }}
          <button v-if="retryOrder" class="ml-2 font-medium text-blue-700 underline" @click="retryPayment">查询订单</button>
        </div>
      </div>
      <HeroSection :loading="loading" :compact="!!videoData" :show-slogan="!videoData" @parse="video.submit" />
      <div v-if="videoError || loading || downloading" class="mx-auto max-w-4xl px-5 pb-4 text-sm">
        <p v-if="videoError" role="alert" class="rounded-xl bg-red-50 p-3 text-red-700">{{ videoError }}</p>
        <div v-else role="status" class="flex items-center gap-3 px-3 text-gray-600">
          {{ stage === 'queued' ? '正在排队…' : (downloading ? '正在准备文件…' : '正在解析视频…') }}
          <button class="text-blue-700 underline" @click="video.cancel">取消</button>
        </div>
      </div>
      <section v-if="videoData" class="mx-auto flex max-w-7xl flex-col gap-6 px-4 py-6 sm:px-6 lg:flex-row lg:gap-8">
        <div class="w-full lg:w-2/5 lg:max-w-[420px] lg:flex-shrink-0">
          <VideoResult :video="videoData" :downloading="downloading" @download="video.save" />
        </div>
        <div class="flex-1 min-w-0">
          <VideoSummary :video-url="videoUrl" :user="user" :feature="feature"
            @need-login="session.open('login')" @open-vip="checkout.open" />
        </div>
      </section>
      <template v-else>
        <FeatureSection />
        <HowToSection />
        <ComparisonSection />
        <PricingSection :available="feature.payment" :busy="payBusy" :limit="feature.free_daily_limit"
          @open-vip="checkout.open" />
        <PlatformSection />
      </template>
    </main>
    <AppFooter />
    <AuthModal :visible="authModalVisible" :initial-mode="authModalMode"
      @close="authModalVisible = false" @success="session.authenticated" />
  </div>
</template>

<script setup>
import { defineAsyncComponent, onMounted, onUnmounted, ref } from 'vue'
import { capabilities } from './api/video.js'
import { useSession } from './composables/useSession.js'
import { useCheckout } from './composables/useCheckout.js'
import { useVideoJob } from './composables/useVideoJob.js'
import AppHeader from './components/AppHeader.vue'
import HeroSection from './components/HeroSection.vue'
import VideoResult from './components/VideoResult.vue'
import FeatureSection from './components/FeatureSection.vue'
import HowToSection from './components/HowToSection.vue'
import ComparisonSection from './components/ComparisonSection.vue'
import PricingSection from './components/PricingSection.vue'
import PlatformSection from './components/PlatformSection.vue'
import AuthModal from './components/AuthModal.vue'
import AppFooter from './components/AppFooter.vue'

const VideoSummary = defineAsyncComponent(() => import('./components/VideoSummary.vue'))
const session = useSession()
const { user, modal: authModalVisible, mode: authModalMode, message: sessionNotice } = session
const feature = ref({ ai: false, asr: false, payment: false, free_daily_limit: 3 })
const video = useVideoJob(user)
const { data: videoData, url: videoUrl, loading, downloading, stage, error: videoError } = video
const checkout = useCheckout(session, feature)
const { saving: payBusy, notice: payNotice, retryOrder } = checkout
const startup = new AbortController()

function retryPayment() {
  if (user.value) void checkout.confirm(retryOrder.value)
  else session.open('login')
}
onMounted(async () => {
  session.clearLegacy()
  void capabilities(startup.signal).then(data => { feature.value = data }).catch(() => {})
  await session.refresh(startup.signal)
  if (!startup.signal.aborted) checkout.checkReturn()
})
onUnmounted(() => startup.abort())
</script>
