// SPDX-License-Identifier: GPL-2.0
/*
 * Multi-manager coexistence for KowSU.
 *
 * - Registry of crowned managers (appid + signature index), RCU protected.
 * - Dynamic manager config (KSU_IOCTL_DYNAMIC_MANAGER, 'K'@103).
 * - Active manager list (KSU_IOCTL_GET_MANAGERS, 'K'@105).
 *
 * Struct layouts mirror uapi/supercall.h; this TU intentionally keeps local
 * mirrors so it does not pull the whole uapi constant set into one more
 * translation unit.
 */
#include <linux/errno.h>
#include <linux/kernel.h>
#include <linux/list.h>
#include <linux/rculist.h>
#include <linux/rcupdate.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/string.h>
#include <linux/types.h>
#include <linux/uaccess.h>

#include "klog.h" // IWYU pragma: keep
#include "manager/manager_identity.h"
#include "manager/throne_tracker.h"

struct ksu_dynamic_manager_cmd {
    __u8 operation;
    unsigned int size;
    __u8 hash[64];
};

struct ksu_manager_entry {
    __u32 uid;
    __u8 signature_index;
} __attribute__((packed));

struct ksu_get_managers_cmd {
    __u16 count;
    __u16 total_count;
    struct ksu_manager_entry managers[];
} __attribute__((packed));

#define KSU_DYNAMIC_MANAGER_OP_SET 0
#define KSU_DYNAMIC_MANAGER_OP_GET 1
#define KSU_DYNAMIC_MANAGER_OP_WIPE 2
#define KSU_DYNAMIC_MANAGER_OP_SET_SYNCHRONOUS 3

struct ksu_manager_node {
    u8 signature_index;
    u16 appid;
    struct list_head list;
    struct rcu_head rcu;
};

static LIST_HEAD(ksu_manager_list);
static DEFINE_SPINLOCK(ksu_manager_list_lock);

struct ksu_dynamic_manager_config {
    unsigned int size;
    char hash[65];
    int is_set;
};

static struct ksu_dynamic_manager_config ksu_dynamic_manager;
static DEFINE_SPINLOCK(ksu_dynamic_manager_lock);

bool ksu_is_manager_appid(u16 appid)
{
    bool found = false;
    struct ksu_manager_node *pos;

    rcu_read_lock();
    list_for_each_entry_rcu (pos, &ksu_manager_list, list) {
        if (pos->appid == appid) {
            found = true;
            break;
        }
    }
    rcu_read_unlock();

    return found;
}

bool ksu_is_manager_uid(u32 uid)
{
    return ksu_is_manager_appid((u16)(uid % KSU_PER_USER_RANGE));
}

bool ksu_has_manager(void)
{
    bool empty;

    rcu_read_lock();
    empty = list_empty(&ksu_manager_list);
    rcu_read_unlock();

    return !empty;
}

void ksu_register_manager(u32 uid, u8 signature_index)
{
    struct ksu_manager_node *node;
    u16 appid = (u16)(uid % KSU_PER_USER_RANGE);

    if (ksu_is_manager_appid(appid))
        return;

    node = kzalloc(sizeof(*node), GFP_ATOMIC);
    if (unlikely(!node))
        return;

    node->appid = appid;
    node->signature_index = signature_index;

    spin_lock(&ksu_manager_list_lock);
    list_add_tail_rcu(&node->list, &ksu_manager_list);
    if (ksu_manager_appid == KSU_INVALID_APPID)
        ksu_manager_appid = appid;
    spin_unlock(&ksu_manager_list_lock);
}

void ksu_unregister_manager(u32 uid)
{
    struct ksu_manager_node *pos, *tmp;
    u16 appid = (u16)(uid % KSU_PER_USER_RANGE);
    bool legacy_changed = false;

    spin_lock(&ksu_manager_list_lock);
    list_for_each_entry_safe (pos, tmp, &ksu_manager_list, list) {
        if (pos->appid == appid) {
            if (ksu_manager_appid == appid)
                legacy_changed = true;
            list_del_rcu(&pos->list);
            kfree_rcu(pos, rcu);
            break;
        }
    }
    if (legacy_changed) {
        ksu_manager_appid = KSU_INVALID_APPID;
        list_for_each_entry (pos, &ksu_manager_list, list) {
            ksu_manager_appid = pos->appid;
            break;
        }
    }
    spin_unlock(&ksu_manager_list_lock);
}

void ksu_unregister_manager_by_signature_index(u8 signature_index)
{
    struct ksu_manager_node *pos, *tmp;
    bool legacy_changed = false;

    // the dynamic manager entry is owned by the config: while a config is set it
    // must survive index-based removals (it is dropped by the next rescan or WIPE)
    if (signature_index == KSU_SIGNATURE_INDEX_DYNAMIC_MANAGER && ksu_is_dynamic_manager_enabled())
        return;

    spin_lock(&ksu_manager_list_lock);
    list_for_each_entry_safe (pos, tmp, &ksu_manager_list, list) {
        if (pos->signature_index == signature_index) {
            if (ksu_manager_appid == pos->appid)
                legacy_changed = true;
            list_del_rcu(&pos->list);
            kfree_rcu(pos, rcu);
        }
    }
    if (legacy_changed) {
        ksu_manager_appid = KSU_INVALID_APPID;
        list_for_each_entry (pos, &ksu_manager_list, list) {
            ksu_manager_appid = pos->appid;
            break;
        }
    }
    spin_unlock(&ksu_manager_list_lock);
}

void ksu_unregister_all_manager(void)
{
    struct ksu_manager_node *pos, *tmp;

    spin_lock(&ksu_manager_list_lock);
    list_for_each_entry_safe (pos, tmp, &ksu_manager_list, list) {
        list_del_rcu(&pos->list);
        kfree_rcu(pos, rcu);
    }
    ksu_manager_appid = KSU_INVALID_APPID;
    spin_unlock(&ksu_manager_list_lock);
}

int ksu_get_manager_signature_index_by_appid(u16 appid)
{
    struct ksu_manager_node *pos;

    rcu_read_lock();
    list_for_each_entry_rcu (pos, &ksu_manager_list, list) {
        if (pos->appid == appid) {
            rcu_read_unlock();
            return pos->signature_index;
        }
    }
    rcu_read_unlock();

    return -ENODATA;
}

bool ksu_is_dynamic_manager_enabled(void)
{
    bool is_set;

    spin_lock(&ksu_dynamic_manager_lock);
    is_set = ksu_dynamic_manager.is_set;
    spin_unlock(&ksu_dynamic_manager_lock);

    return is_set;
}

struct ksu_apk_sign_key ksu_get_dynamic_manager_sign(void)
{
    struct ksu_apk_sign_key sign_key = { .size = 0, .sha256 = NULL };

    spin_lock(&ksu_dynamic_manager_lock);
    if (ksu_dynamic_manager.is_set) {
        sign_key.size = ksu_dynamic_manager.size;
        sign_key.sha256 = ksu_dynamic_manager.hash;
    }
    spin_unlock(&ksu_dynamic_manager_lock);

    return sign_key;
}

static int ksu_dynamic_manager_validate(const struct ksu_dynamic_manager_cmd *cmd)
{
    int i;

    if (cmd->size < 0x100 || cmd->size > 0x1000) {
        pr_err("dynamic_manager: invalid size: 0x%x\n", cmd->size);
        return -EINVAL;
    }

    for (i = 0; i < 64; i++) {
        char c = (char)cmd->hash[i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) {
            pr_err("dynamic_manager: invalid hash char at %d\n", i);
            return -EINVAL;
        }
    }

    return 0;
}

int ksu_handle_dynamic_manager(struct ksu_dynamic_manager_cmd *cmd)
{
    int ret = 0;

    if (!cmd)
        return -EINVAL;

    switch (cmd->operation) {
    case KSU_DYNAMIC_MANAGER_OP_SET_SYNCHRONOUS:
    case KSU_DYNAMIC_MANAGER_OP_SET: {
        ret = ksu_dynamic_manager_validate(cmd);
        if (ret)
            return ret;

        spin_lock(&ksu_dynamic_manager_lock);
        ksu_dynamic_manager.size = cmd->size;
        memcpy(ksu_dynamic_manager.hash, cmd->hash, 64);
        ksu_dynamic_manager.hash[64] = '\0';
        ksu_dynamic_manager.is_set = 1;
        spin_unlock(&ksu_dynamic_manager_lock);

        pr_info("dynamic_manager: set size=0x%x hash=%.16s\n", cmd->size, ksu_dynamic_manager.hash);
        // config changed: rebuild the registry from the new signature set
        track_throne(false);
        break;
    }
    case KSU_DYNAMIC_MANAGER_OP_GET:
        spin_lock(&ksu_dynamic_manager_lock);
        if (ksu_dynamic_manager.is_set) {
            cmd->size = ksu_dynamic_manager.size;
            memcpy(cmd->hash, ksu_dynamic_manager.hash, 64);
        } else {
            ret = -ENODATA;
        }
        spin_unlock(&ksu_dynamic_manager_lock);
        break;
    case KSU_DYNAMIC_MANAGER_OP_WIPE:
        spin_lock(&ksu_dynamic_manager_lock);
        ksu_dynamic_manager.is_set = 0;
        ksu_dynamic_manager.size = 0;
        memset(ksu_dynamic_manager.hash, 0, sizeof(ksu_dynamic_manager.hash));
        spin_unlock(&ksu_dynamic_manager_lock);

        ksu_unregister_manager_by_signature_index(KSU_SIGNATURE_INDEX_DYNAMIC_MANAGER);
        pr_info("dynamic_manager: wiped\n");
        break;
    default:
        pr_err("dynamic_manager: invalid operation: %d\n", cmd->operation);
        return -EINVAL;
    }

    return ret;
}

int ksu_handle_get_managers_cmd(struct ksu_get_managers_cmd __user *arg, struct ksu_get_managers_cmd *cmd)
{
    struct ksu_manager_node *pos;
    struct ksu_manager_entry *entries;
    u16 max_allowed;
    int count = 0;
    int copy_count;

    if (!arg || !cmd)
        return -EINVAL;

    // userspace asks with the count it allocated room for; no extra cap here
    max_allowed = cmd->count;

    entries = kcalloc(max_allowed, sizeof(*entries), GFP_KERNEL);
    if (!entries && max_allowed)
        return -ENOMEM;

    rcu_read_lock();
    list_for_each_entry_rcu (pos, &ksu_manager_list, list) {
        if (count < max_allowed) {
            entries[count].uid = pos->appid;
            entries[count].signature_index = pos->signature_index;
        }
        count++;
    }
    rcu_read_unlock();

    copy_count = min_t(int, count, (int)max_allowed);

    if (copy_count && copy_to_user((char __user *)arg + sizeof(*cmd), entries,
                                   copy_count * sizeof(*entries))) {
        kfree(entries);
        return -EFAULT;
    }

    cmd->total_count = (u16)count;
    cmd->count = (u16)copy_count;

    kfree(entries);
    return 0;
}
