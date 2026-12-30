<template>
  <Transition name="op-overlay-fade">
    <div
      v-if="visible"
      class="op-overlay"
      role="alertdialog"
      aria-busy="true"
      aria-live="polite"
      data-testid="operation-overlay"
    >
      <div class="op-card">
        <span class="op-spinner" aria-hidden="true"></span>
        <div class="op-text">
          <p class="op-title">{{ title }}</p>
          <p v-if="detail" class="op-detail">{{ detail }}</p>
        </div>
      </div>
    </div>
  </Transition>
</template>

<script setup lang="ts">
/**
 * OperationOverlay - 长耗时操作（远端读写）等待遮罩。
 * 覆盖当前容器并提供旋转动画与进度文案，避免用户得不到任何过程反馈。
 */
withDefaults(
  defineProps<{
    visible: boolean
    title?: string
    detail?: string
  }>(),
  {
    title: '正在处理',
    detail: '',
  },
)
</script>

<style scoped>
.op-overlay {
  position: fixed;
  inset: 0;
  z-index: var(--z-blocking);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(15, 23, 42, 0.45);
  backdrop-filter: blur(2px);
}

.op-card {
  display: flex;
  align-items: flex-start;
  gap: 16px;
  max-width: 460px;
  padding: 22px 26px;
  border-radius: 14px;
  background: var(--bg-card);
  box-shadow: 0 18px 48px rgba(15, 23, 42, 0.25);
}

.op-spinner {
  flex: 0 0 auto;
  width: 26px;
  height: 26px;
  margin-top: 2px;
  border: 3px solid var(--status-running-bg);
  border-top-color: var(--accent-blue);
  border-radius: 50%;
  animation: bio-spin 0.8s linear infinite;
}

.op-text {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.op-title {
  margin: 0;
  font-size: 0.95rem;
  font-weight: 700;
  color: var(--text-strong);
}

.op-detail {
  margin: 0;
  font-size: 0.82rem;
  line-height: 1.55;
  color: var(--text-secondary);
}

.op-overlay-fade-enter-active,
.op-overlay-fade-leave-active {
  transition: opacity 0.15s ease;
}

.op-overlay-fade-enter-from,
.op-overlay-fade-leave-to {
  opacity: 0;
}
</style>
