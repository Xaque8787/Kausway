# MPL-2.0 notice provenance

`MPL-2.0.txt` is the license text copied verbatim from the pinned UniFFI 0.33.0 tag:

https://github.com/mozilla/uniffi-rs/blob/v0.33.0/LICENSE

UniFFI crate archives omit the shared repository license. The client binding
artifact builder explicitly opts into this fallback only for dependencies whose
declared license is exactly `MPL-2.0`. Existing binary/Android notice generation
does not opt into this extra fallback. The upstream source/version is also
recorded in each dependency's bundled metadata.
