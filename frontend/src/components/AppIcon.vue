<template>
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"
    stroke-linejoin="round" aria-hidden="true" focusable="false">
    <use :href="'/icons.svg#' + name" />
  </svg>
</template>

<script setup>
defineProps({ name: { type: String, required: true } })
</script>
