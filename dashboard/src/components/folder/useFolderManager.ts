/**
 * 通用文件夹树工具函数
 */
import type { FolderTreeNode } from './types';

/**
 * 收集文件夹及其所有子文件夹的 ID
 * 用于禁用移动对话框中不能选择的目标
 */
export function collectFolderAndChildrenIds(
  folderTree: FolderTreeNode[],
  folderId: string
): string[] {
  const ids: string[] = [folderId];
  
  const collectChildIds = (nodes: FolderTreeNode[]): boolean => {
    for (const node of nodes) {
      if (node.folder_id === folderId) {
        const collectAllChildren = (children: FolderTreeNode[]) => {
          for (const child of children) {
            ids.push(child.folder_id);
            if (child.children) {
              collectAllChildren(child.children);
            }
          }
        };
        if (node.children) {
          collectAllChildren(node.children);
        }
        return true;
      }
      if (node.children && collectChildIds(node.children)) {
        return true;
      }
    }
    return false;
  };
  
  collectChildIds(folderTree);
  return ids;
}
