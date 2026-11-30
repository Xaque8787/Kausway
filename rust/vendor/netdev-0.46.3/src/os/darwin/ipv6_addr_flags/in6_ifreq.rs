//! Kausway compatibility definition for the 64-bit Darwin IPv6 interface ioctl.
//!
//! libc 0.2.191 exposes in6_ifreq on macOS but not iOS. The layout below retains
//! the upstream ioctl operation on iOS without changing macOS's libc binding.
//! Source: apple-oss-distributions/xnu, xnu-11417.101.15, bsd/netinet6/in6_var.h.
//! The largest union member is icmp6_ifstat: 34 u_quad_t counters (272 bytes).

use std::mem::{align_of, offset_of, size_of};

#[repr(C)]
pub(super) struct In6IfReq {
    pub(super) ifr_name: [libc::c_char; libc::IFNAMSIZ],
    pub(super) ifr_ifru: In6IfRu,
}

#[repr(C)]
pub(super) union In6IfRu {
    pub(super) ifru_addr: libc::sockaddr_in6,
    pub(super) ifru_flags6: libc::c_int,
    // Reserve the complete kernel union, including its 64-bit alignment.
    _storage: [u64; 34],
}

// All Apple SDK targets supported by Kausway are 64-bit. Fail compilation rather
// than pass a wrongly sized/aligned buffer if a different layout is introduced.
const _: () = {
    assert!(size_of::<usize>() == 8);
    assert!(size_of::<In6IfReq>() == 288);
    assert!(align_of::<In6IfReq>() == 8);
    assert!(offset_of!(In6IfReq, ifr_ifru) == 16);
    assert!(offset_of!(In6IfRu, ifru_addr) == 0);
    assert!(offset_of!(In6IfRu, ifru_flags6) == 0);
    assert!(size_of::<In6IfReq>() == ((super::SIOCGIFAFLAG_IN6 >> 16) & 0x1fff) as usize);
};

// macOS provides the authoritative libc layout: verify our shared Darwin buffer
// against it on both supported Mac architectures, even though macOS still uses libc.
#[cfg(target_os = "macos")]
const _: () = {
    assert!(size_of::<In6IfReq>() == size_of::<libc::in6_ifreq>());
    assert!(align_of::<In6IfReq>() == align_of::<libc::in6_ifreq>());
    assert!(offset_of!(In6IfReq, ifr_ifru) == offset_of!(libc::in6_ifreq, ifr_ifru));
};
