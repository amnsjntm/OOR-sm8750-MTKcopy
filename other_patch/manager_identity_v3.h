#ifndef __KSU_H_MANAGER_IDENTITY
#define __KSU_H_MANAGER_IDENTITY

#include <linux/cred.h>
#include <linux/errno.h>
#include <linux/types.h>

#define KSU_INVALID_APPID -1
#define KSU_PER_USER_RANGE 100000

/* Signature index values used by the multi-manager registry.
 * 0..N are signature table entries (KowSU / BakaSU / KernelSU official);
 * 255 is reserved for the dynamic (runtime configured) manager entry. */
#define KSU_SIGNATURE_INDEX_DYNAMIC_MANAGER 255
#define KSU_SIGNATURE_INDEX_KSU_DEBUG 254

struct ksu_apk_sign_key {
    unsigned int size;
    const char *sha256;
};

struct ksu_dynamic_manager_cmd;

#ifdef CONFIG_KSU_DISABLE_MANAGER
static inline bool ksu_is_manager_appid_valid()
{
    return true;
}

static inline bool is_manager()
{
    return current_uid().val == 0;
}

static inline bool is_uid_manager(uid_t uid)
{
    return uid == 0;
}

static inline uid_t ksu_get_manager_appid()
{
    return 0;
}

static inline void ksu_set_manager_appid(uid_t appid)
{
    (void)appid;
}

static inline void ksu_invalidate_manager_uid()
{
}

static inline bool ksu_is_manager_uid(u32 uid)
{
    return uid == 0;
}

static inline bool ksu_is_manager_appid(u16 appid)
{
    return appid == 0;
}

static inline void ksu_register_manager(u32 uid, u8 signature_index)
{
    (void)uid;
    (void)signature_index;
}

static inline void ksu_unregister_manager(u32 uid)
{
    (void)uid;
}

static inline void ksu_unregister_manager_by_signature_index(u8 signature_index)
{
    (void)signature_index;
}

static inline void ksu_unregister_all_manager(void)
{
}

static inline bool ksu_has_manager(void)
{
    return true;
}

static inline int ksu_get_manager_signature_index_by_appid(u16 appid)
{
    (void)appid;
    return -EOPNOTSUPP;
}

static inline bool ksu_is_dynamic_manager_enabled(void)
{
    return false;
}

static inline struct ksu_apk_sign_key ksu_get_dynamic_manager_sign(void)
{
    struct ksu_apk_sign_key sign_key = { .size = 0, .sha256 = NULL };
    return sign_key;
}

static inline int ksu_handle_dynamic_manager(struct ksu_dynamic_manager_cmd *cmd)
{
    (void)cmd;
    return -EOPNOTSUPP;
}

struct ksu_get_managers_cmd;

static inline int ksu_handle_get_managers_cmd(struct ksu_get_managers_cmd __user *arg,
                                              struct ksu_get_managers_cmd *cmd)
{
    (void)arg;
    (void)cmd;
    return -EOPNOTSUPP;
}
#else
extern uid_t ksu_manager_appid; // DO NOT DIRECT USE

/* multi-manager registry + dynamic manager (implemented in manager/manager_list.c) */
bool ksu_is_manager_appid(u16 appid);
bool ksu_is_manager_uid(u32 uid);
bool ksu_has_manager(void);
void ksu_register_manager(u32 uid, u8 signature_index);
void ksu_unregister_manager(u32 uid);
void ksu_unregister_manager_by_signature_index(u8 signature_index);
void ksu_unregister_all_manager(void);
int ksu_get_manager_signature_index_by_appid(u16 appid);
bool ksu_is_dynamic_manager_enabled(void);
struct ksu_apk_sign_key ksu_get_dynamic_manager_sign(void);
int ksu_handle_dynamic_manager(struct ksu_dynamic_manager_cmd *cmd);

static inline bool ksu_is_manager_appid_valid()
{
    return ksu_manager_appid != KSU_INVALID_APPID || ksu_has_manager();
}

static inline bool is_manager()
{
    u32 appid = current_uid().val % KSU_PER_USER_RANGE;
    return unlikely(ksu_manager_appid == appid) || unlikely(ksu_is_manager_appid((u16)appid));
}

static inline bool is_uid_manager(uid_t uid)
{
    u32 appid = uid % KSU_PER_USER_RANGE;
    return unlikely(ksu_manager_appid == appid) || unlikely(ksu_is_manager_appid((u16)appid));
}

static inline uid_t ksu_get_manager_appid()
{
    return ksu_manager_appid;
}

static inline void ksu_set_manager_appid(uid_t appid)
{
    ksu_manager_appid = appid;
}

static inline void ksu_invalidate_manager_uid()
{
    ksu_manager_appid = KSU_INVALID_APPID;
}
#endif

#endif // __KSU_H_MANAGER_IDENTITY
