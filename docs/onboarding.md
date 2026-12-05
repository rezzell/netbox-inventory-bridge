# Onboarding physical nodes

Bind each Kubernetes node to one NetBox Device, then synchronize its hardware and lifecycle observations. Physical placement remains curated unless you separately enable placement management. A Device can be inventoried before its final rack or chassis-bay assignment.

## Choose the registration path

**Use existing inventory:** create or locate the correct Device in NetBox, configure its physical topology if known, and bind the node to its Device ID.

**Register first, arrange later:** create the node Device administratively, bind it and synchronize inventory, then place that same Device into its final rack or parent bay. Keep its Device ID unchanged. Version 0.3.0 requires this administrative creation step: neither runtime automatically creates Devices. Automatic registration is a proposed opt-in extension, not a released configuration option. Optional placement catalogue creation does not create node Devices or parent chassis.

For a four-node 2U server, use one 2U parent Device with four Device Bays and a separate 0U child Device for each actual node. Each node owns its own CPU/DIMM modules and interfaces. Device Bays hold autonomous child Devices; CPU/DIMM Module Bays are different objects. See [NetBox Device Bays](https://netbox.readthedocs.io/en/stable/models/dcim/devicebay/) and [parent/child device types](https://netbox.readthedocs.io/en/stable/models/dcim/devicetype/#parentchild-status).

## Establish identity before enabling writes

1. Collect hardware facts using the existing collector interface. Treat snapshots and serials as sensitive inventory; keep them out of public repositories and unrestricted logs.
2. Confirm the Device represents this individual node. If sleds share a chassis product serial, select a usable unique board serial and record it as that child Device's NetBox serial. Do not map several nodes to one chassis Device.
3. Configure the exact Kubernetes node name and positive Device ID. Both runtimes must use consistent mappings. Device IDs must be unique across configured nodes.

Runtime JSON example, using fictional values:

```json
{
  "device_mappings": {
    "worker-01.example.com": {
      "device_id": 123,
      "serial_source": "board_serial",
      "expected_serial": "REVIEWED-BOARD-SERIAL"
    }
  }
}
```

`serial_source` defaults to `product_serial`; `expected_serial` is an optional additional check. The selected observed serial must match the mapped Device's serial before hardware writes. A missing or mismatched serial blocks hardware reconciliation; the lifecycle companion uses its separate ownership and Node UID checks. Hostnames and serials do not automatically select a Device.

4. Provision the custom fields, scoped accounts and credentials described in the [administrator bootstrap guide](../apps/node-hardware-inventory/activation/README.md). Keep credentials and installation-specific topology outside this portable repository.
5. Inspect the hardware dry-run plan. It is entirely offline and does not verify the remote Device or serial. Verify the NetBox record separately before enabling live hardware writes; inspect results and ownership markers afterward.
6. Keep placement disabled while manually arranging inventory. If enabled later, leave fields you want to curate unmanaged, especially `cluster`. Explicit cluster placement can overwrite the current NetBox cluster assignment; Kubernetes `cluster_id` does not set it automatically. Catalogue creation stays disabled by default.

See [runtime configuration](../apps/node-hardware-inventory/README.md) and [Helm configuration](../charts/netbox-node-inventory/README.md) for the actual runtime and chart syntax.

## Install an existing node into its bay later

Create or locate the parent chassis and its four empty Device Bays. Use a parent-capable chassis type and a compatible 0U child-device type for the nodes. Before installation, assign each child to the **same Site and Rack** as the parent, leaving its rack-unit position blank. NetBox's Populate selector excludes children in another rack, including children with no rack when the parent has one. Use the parent chassis for rack-unit occupancy.

On the parent Device's **Device Bays** tab, use the small green **server-plus** icon at the right of the bay row (tooltip: **Install device**). This opens the Populate form: select the **Child Device** and submit. The action's route is `/dcim/device-bays/<bay-id>/populate/`; it requires the appropriate NetBox change permission. Select the **existing** child Device and confirm the physical slot yourself rather than deriving it from a hostname. Leave unused bays empty.

Keep the child's Device ID, serial and node mapping. Its existing components and observations stay attached to the same record. Check the parent bay, inherited placement and next sync result after installation. Do not recreate or delete a node to place it into a bay. Changing a Device type does not regenerate its components ([NetBox Devices](https://netbox.readthedocs.io/en/stable/models/dcim/device/)).

Hardware/lifecycle sync does not assign or remove parent bays. Optional placement blocks independent site/location/rack changes for a child Device and rack changes for a Device with an assigned rack position. These protections do not block an explicitly configured cluster-placement change. Subsequent syncs must preserve the manually chosen containment relationship.

## Virtual machines

Choose a VM target before registration when the Kubernetes node is a guest. NetBox VMs and DCIM Devices are separate object types; assigning a Device to a cluster does not convert it into a VM. Version 0.3.0 has no VM target support. Do not bind guest observations to a hypervisor Device or create physical host components from guest CPU/memory/interface data. Future VM support must preserve independently curated VM host and virtualization-cluster associations; see the [proposed centralized-write topology contract](centralized-writes-design.md#physical-topology-and-virtualization-boundaries).
