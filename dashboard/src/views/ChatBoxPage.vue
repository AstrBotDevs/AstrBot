<script setup>
import Chat from '@/components/chat/Chat.vue'
import { useCustomizerStore } from '@/stores/customizer';
const customizer = useCustomizerStore();
</script>

<template>
    <v-app :theme="customizer.uiTheme" style="height: 100%; width: 100%;">
        <div
            style="height: 100%; width: 100%; display: flex; flex-direction: column; align-items: center; justify-content: center;">
            <div id="container">
                <!-- Chat.vue teleports its workbench launch button here. The
                     full dashboard provides this node in VerticalHeader; the
                     embedded ChatBox has no such header. -->
                <div id="chat-workbench-header"></div>
                <Chat :chatbox-mode="true"></Chat>
            </div>
        </div>
    </v-app>
</template>

<style scoped>
#container {
    width: 100%;
    height: 100vh;
}

#chat-workbench-header {
    position: fixed;
    top: 12px;
    right: 12px;
    z-index: 10;
    display: flex;
    align-items: center;
    gap: 8px;
}
</style>