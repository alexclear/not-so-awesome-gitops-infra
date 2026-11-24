#!/usr/bin/env python3
"""An independent decoder of NetFlow v9, written from RFC 3954.

The decoder is deliberately **not** the code of the generator of the
datagram of the provenance: it reads the bytes the way a collector reads
them, and it therefore refuses a datagram that the generator believes to
be a valid one.

The decoder follows the specification literally:

  * the header of six fields of twenty bytes;

  * a FlowSet, which is a FlowSet ID and a length, and the length is
    the number of the bytes of the FlowSet, header included;

  * a **Template FlowSet**, whose FlowSet ID is `0`, and whose records
    declare the fields of the data records as the pairs of the
    identifier of the field and of the length of its value. The record
    carries **no value**: a decoder that skips the bytes of a value
    would accept a template that embeds them, and it would then read
    the value of the source address as the identifier of the next
    field;

  * a **Data FlowSet**, whose FlowSet ID is the identifier of the
    template that its records refer to, and whose records carry the
    **values** of the fields and **no identifier of the template**: a
    decoder that reads an identifier at the beginning of the record
    would accept a record that repeats it, and it would then shift
    every value that follows it.

The decoder raises an error when the datagram does not have that
structure, and it therefore **rejects** a datagram that carries no
FlowSet at all.
"""

from __future__ import annotations

import struct

# The identifier of the **Template FlowSet**, as the section 3 of the
# specification declares it.
TEMPLATE_FLOWSET_ID = 0

# The **alignment** of the FlowSets, as the section 3.3.1 recommends.
FLOWSET_ALIGNMENT = 4


class MalformedDatagram(Exception):
    """The datagram does not have the structure of RFC 3954."""


def decode_netflow_v9(datagram: bytes) -> dict:
    """Decode a datagram of NetFlow v9, as RFC 3954 defines it.

    The answer carries the header of the datagram, the list of the
    FlowSets, the templates that the datagram declares and the records
    that the datagram carries. The values of the records are the raw
    bytes of the fields, and the caller decodes them with the widths
    that the template declares.
    """
    if len(datagram) < 20:
        raise MalformedDatagram("the datagram is shorter than the header")

    (
        version,
        count,
        sys_uptime,
        unix_seconds,
        sequence,
        source_id,
    ) = struct.unpack(">HHIIII", datagram[:20])

    if version != 9:
        raise MalformedDatagram(f"the version is {version} and not 9")

    decoded = {
        "version": version,
        "count": count,
        "sys_uptime": sys_uptime,
        "unix_seconds": unix_seconds,
        "sequence": sequence,
        "source_id": source_id,
        "flowsets": [],
        "templates": {},
        "records": [],
    }

    offset = 20
    while offset < len(datagram):
        if offset + 4 > len(datagram):
            raise MalformedDatagram("a FlowSet header is truncated")
        flowset_id, flowset_length = struct.unpack(">HH", datagram[offset : offset + 4])
        if flowset_length < 4:
            raise MalformedDatagram(
                f"the FlowSet {flowset_id} declares the length {flowset_length}"
            )
        if offset + flowset_length > len(datagram):
            raise MalformedDatagram(
                f"the FlowSet {flowset_id} claims {flowset_length} bytes and the "
                f"datagram carries {len(datagram) - offset}"
            )
        body = datagram[offset + 4 : offset + flowset_length]
        decoded["flowsets"].append((flowset_id, flowset_length))

        if flowset_id == TEMPLATE_FLOWSET_ID:
            _decode_template(body, decoded)
        else:
            _decode_data(body, flowset_id, decoded)

        offset += flowset_length

    if not decoded["flowsets"]:
        raise MalformedDatagram("the datagram carries no FlowSet")
    return decoded


def _decode_template(body: bytes, decoded: dict) -> None:
    """Decode the template records of a Template FlowSet.

    A template record is the identifier of the template, the number of
    its fields and the **descriptors** of the fields. A descriptor is
    the pair of the identifier of the field and of the length of its
    value, and the record carries **no value**: a decoder that skips
    the bytes of a value would accept a template that embeds them.
    """
    offset = 0
    while offset < len(body):
        if offset + 4 > len(body):
            raise MalformedDatagram("a template record is truncated")
        template_id, field_count = struct.unpack(">HH", body[offset : offset + 4])
        offset += 4
        fields = []
        for _ in range(field_count):
            if offset + 4 > len(body):
                raise MalformedDatagram("a field of a template record is truncated")
            field_type, field_length = struct.unpack(">HH", body[offset : offset + 4])
            offset += 4
            fields.append((field_type, field_length))
        decoded["templates"][template_id] = fields


def _decode_data(body: bytes, flowset_id: int, decoded: dict) -> None:
    """Decode the data records of a Data FlowSet.

    A data record carries the **values** of the fields that the
    template declares, and it carries **no identifier of the template**:
    the FlowSet that carries the record already declares it. A decoder
    that reads an identifier at the beginning of the record would
    accept a record that repeats it, and it would then shift every
    value that follows it.
    """
    fields = decoded["templates"].get(flowset_id)
    if fields is None:
        raise MalformedDatagram(
            f"the Data FlowSet {flowset_id} has no template in the datagram"
        )
    offset = 0
    while offset < len(body):
        if offset == 0:
            # The **padding** of the FlowSet is not a record: a FlowSet
            # whose length is a multiple of four carries no padding at
            # all, and the padding of a FlowSet that carries one is
            # only ever at its end.
            pass
        values = {}
        for field_type, field_length in fields:
            if offset + field_length > len(body):
                raise MalformedDatagram("the value of a field is truncated")
            values[field_type] = body[offset : offset + field_length]
            offset += field_length
        if not values:
            break
        decoded["records"].append(values)
        # The remainder of the FlowSet is the padding that aligns it.
        remainder = len(body) - offset
        if remainder and remainder < FLOWSET_ALIGNMENT:
            offset = len(body)


def integer_of(value: bytes) -> int:
    """Return the integer that the bytes carry."""
    return int.from_bytes(value, "big")


def address_of(value: bytes) -> str:
    """Return the address that four bytes carry."""
    return ".".join(str(byte) for byte in value)
