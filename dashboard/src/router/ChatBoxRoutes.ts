import { chatWorkspaceRoutes } from './chatNavigation';

const ChatBoxPage = () => import('@/views/ChatBoxPage.vue');

const ChatBoxRoutes = {
    path: '/chatbox',
    component: () => import('@/layouts/blank/BlankLayout.vue'),
    children: [
        {
            name: 'ChatBox',
            path: '/chatbox',
            component: ChatBoxPage,
            meta: { chatWorkspace: 'chat' as const },
            children: [
                ...chatWorkspaceRoutes.map((workspace) => ({
                    ...workspace,
                    name: `ChatBox${workspace.name}`,
                    component: ChatBoxPage,
                })),
                {
                    path: ':conversationId',
                    name: 'ChatBoxDetail',
                    component: ChatBoxPage,
                    props: true
                }
            ]
        }
    ]
};

export default ChatBoxRoutes;
