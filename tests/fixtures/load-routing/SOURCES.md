# Load-routing fixture sources

These cases express the routing contract in GoalFlow terms; they are not copied
from the source implementations or paper.

* Envoy, [least-request tests: Normal and PNC](https://github.com/envoyproxy/envoy/blob/main/test/extensions/load_balancing_policies/least_request/least_request_lb_test.cc#L72-L134)
* Envoy, [full scan, weighting, and pending requests](https://github.com/envoyproxy/envoy/blob/main/test/extensions/load_balancing_policies/least_request/least_request_lb_test.cc#L142-L264)
* Envoy, [slow-start recovery cases](https://github.com/envoyproxy/envoy/blob/main/test/extensions/load_balancing_policies/least_request/least_request_lb_test.cc#L348-L450)
* Envoy, [circuit-breaker integration cases](https://github.com/envoyproxy/envoy/blob/main/test/integration/circuit_breakers_integration_test.cc#L27-L73)
* Azar, Broder, Karlin, and Upfal, [Balanced Allocations](https://cs.brown.edu/people/eupfal/papers/SICOMP29.pdf)

The fixture timestamps are deliberately fixed so every routing decision is a
pure function of its request.
