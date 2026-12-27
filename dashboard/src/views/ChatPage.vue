<script setup>
import Chat from '@/components/chat/Chat.vue'
</script>

<template>
    <div class="chat-container">
        <Chat />
    </div>
</template>

<style lang="scss" scoped>
.chat-container {
    height: calc(100vh - 60px)
}
</style>