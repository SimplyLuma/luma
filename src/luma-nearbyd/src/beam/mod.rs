// SPDX-License-Identifier: Apache-2.0
//! org.projectluma.Beam1 (ADR-060, docs/beam/api.md §5, routes.md): the screen table, the route plug-in host
//! and sessions. The built-in `beam` route lists Luma receivers found by nearbyd.

mod codes;
pub mod engine;
pub mod routes;
pub mod screens;
pub mod service;
