import { onMounted, onUnmounted, ref } from 'vue'

export function useSectionAnimation() {
  const sectionRef = ref(null)
  const visible = ref(false)
  let observer

  onMounted(() => {
    if (!sectionRef.value || !('IntersectionObserver' in window) || window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      visible.value = true
      return
    }
    observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) {
        visible.value = true
        observer.disconnect()
      }
    }, { threshold: 0.08 })
    observer.observe(sectionRef.value)
  })
  onUnmounted(() => observer?.disconnect())
  return { sectionRef, visible }
}
